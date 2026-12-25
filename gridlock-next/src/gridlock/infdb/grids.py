"""Download the pandapower nets pylovo stored in ``pylovo.grid_result``."""

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg

from gridlock.infdb import cache as files
from gridlock.infdb.database import connect, require_columns
from gridlock.infdb.errors import InfdbError
from gridlock.infdb.models import GridQuery, GridSummary, InfdbGrid
from gridlock.infdb.settings import Settings, load_settings

logger = logging.getLogger(__name__)

GridId = tuple[int, int]
"""kcid and bcid, unique within a version and postcode."""

OLD_PYLOVO = "The database was written by a pylovo too old for GridLock; migrate it."
GRID_COLUMNS = {
    "version": ("version_id", "created_at"),
    "grid_result": ("version_id", "plz", "kcid", "bcid", "grid"),
}


def fetch_grids(queries: Sequence[GridQuery], cache: Path) -> list[InfdbGrid]:
    """Download the nets of all queries, in the order of the queries.

    A query for a whole postcode yields its grids ordered by kcid and bcid. Without
    ``version`` the newest version holding the postcode is used and logged.
    """
    settings = load_settings()
    found = [_from_cache(settings, query, cache) for query in queries]
    if any(grids is None for grids in found):
        with connect(settings) as connection:
            require_columns(connection, "pylovo", GRID_COLUMNS, OLD_PYLOVO)
            found = [
                _download(connection, settings, query, cache)
                if grids is None
                else grids
                for query, grids in zip(queries, found, strict=True)
            ]
    return [grid for grids in found for grid in grids or []]


def list_grids(plz: int) -> list[GridSummary]:
    """List every grid of a postcode, newest version first."""
    columns = {
        "version": ("version_id", "created_at"),
        "grid_result": (
            *("version_id", "plz", "kcid", "bcid"),
            *("grid_result_id", "transformer_rated_power"),
        ),
        "buildings_result": ("version_id", "grid_result_id"),
    }
    with connect(load_settings()) as connection:
        require_columns(connection, "pylovo", columns, OLD_PYLOVO)
        rows = connection.execute(
            "SELECT v.version_id, v.created_at, g.kcid, g.bcid,"
            "       g.transformer_rated_power,"
            "       (SELECT count(*) FROM pylovo.buildings_result b"
            "         WHERE b.version_id = g.version_id"
            "           AND b.grid_result_id = g.grid_result_id)"
            "  FROM pylovo.grid_result g JOIN pylovo.version v USING (version_id)"
            " WHERE g.plz = %s"
            " ORDER BY v.created_at DESC, v.version_id DESC, g.kcid, g.bcid",
            (plz,),
        ).fetchall()
    return [GridSummary(*row) for row in rows]


def _grid(
    settings: Settings, version: str, plz: int, grid_id: GridId, cache: Path
) -> InfdbGrid:
    kcid, bcid = grid_id
    folder = _folder(settings, version, cache)
    return InfdbGrid(plz, kcid, bcid, version, folder / f"{plz}_{kcid}_{bcid}.json")


def _folder(settings: Settings, version: str, cache: Path) -> Path:
    return cache / "grids" / files.digest(*settings.identity, version)


def _postcode_index(settings: Settings, version: str, plz: int, cache: Path) -> Path:
    """Path of the list of a postcode's grids, written once all of them are there."""
    return _folder(settings, version, cache) / f"{plz}.index.json"


def _from_cache(
    settings: Settings, query: GridQuery, cache: Path
) -> list[InfdbGrid] | None:
    """Return the grids of a query that pins its version, if all are cached."""
    if query.version is None:
        return None
    ids = _pinned_id(query)
    if ids is None:
        index = _postcode_index(settings, query.version, query.plz, cache)
        if not index.exists():
            return None
        ids = [(kcid, bcid) for kcid, bcid in json.loads(index.read_text())]
    grids = [_grid(settings, query.version, query.plz, id_, cache) for id_ in ids]
    if not all(grid.path.exists() for grid in grids):
        return None
    for grid in grids:
        files.log_reuse(f"InfDB grid {grid.name} version {grid.version}", grid.path)
    return grids


def _pinned_id(query: GridQuery) -> list[GridId] | None:
    if query.kcid is None or query.bcid is None:
        return None
    return [(query.kcid, query.bcid)]


def _download(
    connection: psycopg.Connection[Any],
    settings: Settings,
    query: GridQuery,
    cache: Path,
) -> list[InfdbGrid]:
    version = _resolve_version(connection, query)
    available = _grid_ids(connection, version, query.plz)
    ids = _pinned_id(query) or available
    if not set(ids) <= set(available):
        raise InfdbError(
            f"InfDB version '{version}' has no grid kcid={query.kcid}, "
            f"bcid={query.bcid} in postcode {query.plz}. Its grids (kcid, bcid): "
            f"{', '.join(map(str, available))}"
        )
    grids = [_grid(settings, version, query.plz, id_, cache) for id_ in ids]
    missing = [grid for grid in grids if not grid.path.exists()]
    for grid in grids:
        if grid not in missing:
            files.log_reuse(f"InfDB grid {grid.name} version {version}", grid.path)
    _download_nets(connection, missing)
    if query.kcid is None:
        index = _postcode_index(settings, version, query.plz, cache)
        files.write(index, json.dumps(ids))
    return grids


def _resolve_version(connection: psycopg.Connection[Any], query: GridQuery) -> str:
    rows = connection.execute(
        "SELECT v.version_id FROM pylovo.version v"
        " WHERE EXISTS (SELECT 1 FROM pylovo.grid_result g"
        "                WHERE g.version_id = v.version_id AND g.plz = %s)"
        " ORDER BY v.created_at DESC, v.version_id DESC",
        (query.plz,),
    ).fetchall()
    versions = [version for (version,) in rows]
    if not versions:
        raise InfdbError(f"InfDB has no pylovo grids for postcode {query.plz}")
    if query.version is None:
        logger.info(
            "InfDB postcode %s: using version '%s', the newest of %s",
            *(query.plz, versions[0], versions),
        )
        return str(versions[0])
    if query.version not in versions:
        raise InfdbError(
            f"InfDB has no version '{query.version}' for postcode {query.plz}; "
            f"available: {', '.join(versions)}"
        )
    return query.version


def _grid_ids(
    connection: psycopg.Connection[Any], version: str, plz: int
) -> list[GridId]:
    return connection.execute(
        "SELECT kcid, bcid FROM pylovo.grid_result"
        " WHERE version_id = %s AND plz = %s ORDER BY kcid, bcid",
        (version, plz),
    ).fetchall()


def _download_nets(
    connection: psycopg.Connection[Any], grids: Sequence[InfdbGrid]
) -> None:
    """Store the nets; grids without a usable one are reported together."""
    unusable = []
    for grid in grids:
        # One query per grid: a net is about a megabyte, a postcode has hundreds.
        row = connection.execute(
            "SELECT grid::text FROM pylovo.grid_result"
            " WHERE version_id = %s AND plz = %s AND kcid = %s AND bcid = %s",
            (grid.version, grid.plz, grid.kcid, grid.bcid),
        ).fetchone()
        text = row[0] if row else None
        if text is None:
            unusable.append(f"{grid.name} (no net stored)")
        elif not _is_pandapower(text):
            unusable.append(f"{grid.name} (not a pandapower net)")
        else:
            files.write(grid.path, text)
            logger.info("InfDB grid %s version %s: downloaded", grid.name, grid.version)
    if unusable:
        raise InfdbError(
            f"InfDB version '{grids[0].version}' holds grids GridLock cannot use: "
            f"{', '.join(unusable)}. Name the usable ones by kcid and bcid instead."
        )


def _is_pandapower(text: str) -> bool:
    """Tell a pandapower net from the AltDSS JSON of pylovo's OpenDSS backend."""
    net = json.loads(text)
    return isinstance(net, dict) and net.get("_class") == "pandapowerNet"
