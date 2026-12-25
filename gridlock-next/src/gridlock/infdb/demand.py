"""Demand time series of the buildings behind each load."""

import json
import logging
from collections.abc import Mapping, Sequence, Set
from pathlib import Path
from typing import Any

import pandas as pd
import pint
import psycopg
from psycopg import sql

from gridlock.infdb import cache as files
from gridlock.infdb.buildings import Building, LoadKey, buildings_by_load, load_keys
from gridlock.infdb.database import connect, require_columns
from gridlock.infdb.errors import InfdbError
from gridlock.infdb.models import DemandSeries, InfdbGrid, LoadInfo, Window
from gridlock.infdb.settings import Settings, load_settings

logger = logging.getLogger(__name__)

NAMED_IN_ERRORS = 10
SERIES_COLUMNS = {
    "entise_ts_metadata": ("id", "name", "objectid", "unit", "source"),
    "entise_ts_data": ("ts_metadata_id", "time", "value"),
}
NO_SERIES = (
    "Building time series come from ro-heat, which writes them only with an EnTiSe "
    "method (1R0C, 1R1C) and `write_timeseries` switched on; INFDB_TIMESERIES_SCHEMA "
    "selects another schema."
)


def fetch_demand(
    grid: InfdbGrid,
    loads: Mapping[int, LoadInfo],
    name: str,
    window: Window,
    cache: Path,
) -> dict[int, DemandSeries]:
    """Download the time series ``name`` summed over the buildings of each load.

    ``name`` is an entry of ``entise_ts_metadata``, e.g. ``ro_heat_heating_load``. Only
    powers can be asked for, since a sum of temperatures means nothing.

    A series belongs to a whole building. Where a building has homes and a business,
    pylovo makes two loads, and each gets the share of its floor area, so that the
    loads together never draw more than the building.

    The CSV has the time stamps of the database in UTC. It starts with the value that
    holds at the start of the window and covers the window completely.
    """
    settings = load_settings()
    keys = load_keys(grid, loads)
    paths = {
        index: cache / "demand" / f"{_file_name(settings, grid, name, window, key)}.csv"
        for index, key in keys.items()
    }
    # The unit file is written last, so its presence means the pair is complete.
    missing = {i: keys[i] for i, path in paths.items() if not _unit_file(path).exists()}
    for index in paths.keys() - missing.keys():
        files.log_reuse(f"InfDB '{name}' of {grid.name} load {index}", paths[index])
    if missing:
        series, unit = _download(settings, grid, missing, name, window)
        for index, values in series.items():
            files.write(paths[index], _to_csv(values))
            files.write(_unit_file(paths[index]), json.dumps({"unit": unit}))
    return {
        index: DemandSeries(path, json.loads(_unit_file(path).read_text())["unit"])
        for index, path in paths.items()
    }


def _file_name(
    settings: Settings, grid: InfdbGrid, name: str, window: Window, key: LoadKey
) -> str:
    return files.digest(
        *(*settings.identity, settings.timeseries_schema),
        *(grid.version, grid.name, grid.stamp),
        *(key.vertex, key.category, name),
        *(window.start.isoformat(), window.end.isoformat()),
    )


def _unit_file(path: Path) -> Path:
    return path.with_suffix(".json")


def _to_csv(series: pd.Series) -> str:
    return series.to_csv(
        index_label="time", header=["value"], date_format="%Y-%m-%dT%H:%M:%S"
    )


def _download(
    settings: Settings,
    grid: InfdbGrid,
    keys: Mapping[int, LoadKey],
    name: str,
    window: Window,
) -> tuple[dict[int, pd.Series], str]:
    schema = settings.timeseries_schema
    with connect(settings) as connection:
        require_columns(connection, schema, SERIES_COLUMNS, NO_SERIES)
        buildings = buildings_by_load(connection, grid, keys)
        objectids = {b.objectid for matches in buildings.values() for b in matches}
        ids, unit = _series_ids(connection, schema, name, objectids)
        logger.info(
            "InfDB '%s' of %s: %d buildings from %s to %s",
            *(name, grid.name, len(ids), window.start, window.end),
        )
        values = _read_values(connection, schema, ids, window)
    series = _checked(values, name, window)
    return {
        index: _sum(series, matches, keys[index].category, f"{grid.name} load {index}")
        for index, matches in buildings.items()
    }, unit


def _series_ids(
    connection: psycopg.Connection[Any],
    schema: str,
    name: str,
    objectids: Set[str],
) -> tuple[dict[int, str], str]:
    """Return the building of each series id, and the unit common to all."""
    table = sql.Identifier(schema, "entise_ts_metadata")
    rows = connection.execute(
        sql.SQL(
            "SELECT id, objectid, unit, source FROM {}"
            " WHERE name = %s AND objectid = ANY(%s) ORDER BY objectid, id"
        ).format(table),
        (name, list(objectids)),
    ).fetchall()
    found = [row[1] for row in rows]
    missing = sorted(objectids - set(found))
    if missing:
        names = connection.execute(
            sql.SQL("SELECT DISTINCT name FROM {} ORDER BY name").format(table)
        ).fetchall()
        raise InfdbError(
            f"InfDB has no series '{name}' for {_some(missing)}. "
            f"Series in schema '{schema}': {', '.join(str(n) for (n,) in names)}"
        )
    ambiguous = sorted({o for o in found if found.count(o) > 1})
    if ambiguous:
        sources = sorted({str(source) for *_, source in rows})
        raise InfdbError(
            f"InfDB has several series '{name}' for {_some(ambiguous)}, from the "
            f"sources {', '.join(sources)}; they cannot be told apart"
        )
    units = sorted({str(unit) for _, _, unit, _ in rows})
    if len(units) > 1:
        raise InfdbError(f"InfDB series '{name}' mixes the units {', '.join(units)}")
    if not _is_power(units[0]):
        raise InfdbError(
            f"InfDB series '{name}' is in '{units[0]}'; only a power can be summed "
            "over the buildings of a load"
        )
    return {series_id: objectid for series_id, objectid, *_ in rows}, units[0]


def _is_power(unit: str) -> bool:
    try:
        return pint.Unit(unit).is_compatible_with("W")
    except (pint.PintError, ValueError):
        return False


def _read_values(
    connection: psycopg.Connection[Any],
    schema: str,
    ids: Mapping[int, str],
    window: Window,
) -> pd.DataFrame:
    """Read each series from the value holding at the start to the first at the end."""
    rows = connection.execute(
        sql.SQL(
            # Materialized, or the bounds could be looked up again for every value.
            "WITH bounds AS MATERIALIZED (SELECT s.id,"
            "  coalesce((SELECT max(p.time) FROM {data} p WHERE p.ts_metadata_id = s.id"
            "    AND p.time <= %(start)s), %(start)s) AS first,"
            "  coalesce((SELECT min(n.time) FROM {data} n WHERE n.ts_metadata_id = s.id"
            "    AND n.time >= %(end)s), %(end)s) AS last"
            "  FROM unnest(%(ids)s::int[]) AS s(id))"
            " SELECT b.id, d.time, d.value FROM bounds b JOIN {data} d"
            "  ON d.ts_metadata_id = b.id AND d.time BETWEEN b.first AND b.last"
        ).format(data=sql.Identifier(schema, "entise_ts_data")),
        {"ids": list(ids), "start": window.start, "end": window.end},
    ).fetchall()
    values = pd.DataFrame(rows, columns=["id", "time", "value"])
    # A missing value leaves a gap, which the checks report with its time.
    values = values.dropna()
    # Categories keep a building without a single value visible to the checks.
    values["building"] = pd.Categorical(values["id"].map(ids), sorted(ids.values()))
    values["time"] = pd.to_datetime(values["time"], utc=True)
    return values


def _checked(values: pd.DataFrame, name: str, window: Window) -> dict[str, pd.Series]:
    """Return one gapless series per building, or raise naming every bad building."""
    series = {}
    problems = []
    for building, rows in values.groupby("building", observed=False):
        one = rows.set_index("time")["value"].sort_index()
        problem = _problem(one, window)
        if problem:
            problems.append(f"building {building} {problem}")
        # The value after the window only told us how long the last one inside holds.
        inside = one[one.index < window.end]
        series[str(building)] = inside if len(inside) > 1 else one
    if problems:
        raise InfdbError(
            f"InfDB series '{name}' does not cover {window.start} to {window.end}: "
            f"{_some(problems, separator='; ')}"
        )
    return series


def _problem(series: pd.Series, window: Window) -> str | None:
    """Say why a series does not give one value for every moment of the window."""
    if len(series) < 2:
        return f"has {len(series)} value(s) there"
    if series.index.has_duplicates:
        first = series.index[series.index.duplicated()][0]
        return f"has several values at {first}"
    steps = series.index.to_series().diff().dropna()
    step = steps.min()
    inside = series[series.index < window.end]
    gaps = steps[(steps > step) & (steps.index < window.end)]
    if inside.empty or inside.index[0] > window.start:
        return f"starts at {series.index[0]}"
    if len(gaps):
        return f"has {len(gaps)} gap(s), the first before {gaps.index[0]}"
    if inside.index[-1] + step < window.end:
        return f"ends at {inside.index[-1] + step}"
    return None


def _sum(
    series: Mapping[str, pd.Series],
    buildings: Sequence[Building],
    category: str,
    load: str,
) -> pd.Series:
    shares = [series[b.objectid] * b.area_share(category) for b in buildings]
    if any(not share.index.equals(shares[0].index) for share in shares):
        names = ", ".join(building.objectid for building in buildings)
        raise InfdbError(
            f"{load}: the series of its buildings {names} have different time stamps "
            "and cannot be summed"
        )
    return sum(shares[1:], start=shares[0])


def _some(items: Sequence[str], separator: str = ", ") -> str:
    """Join the first items; a postcode would otherwise fill the screen."""
    more = len(items) - NAMED_IN_ERRORS
    text = separator.join(items[:NAMED_IN_ERRORS])
    return f"{text} and {more} more" if more > 0 else text
