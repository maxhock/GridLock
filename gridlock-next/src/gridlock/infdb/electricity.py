"""Annual electricity of the buildings behind each load."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg

from gridlock.infdb import cache as files
from gridlock.infdb.buildings import (
    RESIDENTIAL,
    Building,
    buildings_by_load,
    load_keys,
)
from gridlock.infdb.database import connect, require_columns
from gridlock.infdb.errors import InfdbError
from gridlock.infdb.grids import OLD_PYLOVO
from gridlock.infdb.models import InfdbGrid, LoadInfo
from gridlock.infdb.settings import load_settings

WH_PER_KWH = 1000.0


def annual_electricity(
    grid: InfdbGrid,
    loads: Mapping[int, LoadInfo],
    cache: Path,
    household_wh: float | None = None,
) -> dict[int, float]:
    """Return the annual electricity of each load in Wh.

    InfDB holds no electricity profiles, measured or synthetic: its only time series
    are Open-Meteo weather and ro-heat's temperatures and heating and cooling loads.
    Annual energy times a standard load profile is therefore the way to electricity.

    pylovo stores consumption values but computes no annual energy itself, so they are
    applied here to the quantities its peak loads use: ``yearly_consumption`` per
    household, and ``yearly_consumption_per_m2`` per gross floor area of the
    non-residential use. Versions generated with load classes use the class's value.

    pylovo 1.2 ships ``yearly_consumption`` = 0 for households, a placeholder its
    grid generation never reads. That is an error here, not a home without
    consumption, unless ``household_wh`` gives the energy of a household instead.
    """
    settings = load_settings()
    keys = load_keys(grid, loads)
    name = files.digest(
        *settings.identity,
        *(grid.version, grid.name, grid.stamp),
        sorted((index, key.vertex, key.category) for index, key in keys.items()),
        household_wh,
    )
    path = cache / "electricity" / f"{name}.json"
    if path.exists():
        files.log_reuse(f"InfDB annual electricity of {grid.name}", path)
        return {int(index): wh for index, wh in json.loads(path.read_text()).items()}
    with connect(settings) as connection:
        buildings = buildings_by_load(connection, grid, keys)
        rates = _Rates(connection, grid.version, household_wh)
    energy = {
        index: WH_PER_KWH
        * sum(rates.annual_kwh(building, keys[index].category) for building in matches)
        for index, matches in buildings.items()
    }
    files.write(path, json.dumps(energy))
    return energy


class _Rates:
    """Consumption per household and per square metre in one pylovo version."""

    def __init__(
        self,
        connection: psycopg.Connection[Any],
        version: str,
        household_wh: float | None,
    ) -> None:
        columns = {
            "consumer_categories": (
                *("definition", "yearly_consumption", "yearly_consumption_per_m2"),
            ),
            "version": ("version_id", "generation_parameters"),
        }
        require_columns(connection, "pylovo", columns, OLD_PYLOVO)
        rows = connection.execute(
            "SELECT definition, CASE WHEN definition = %s THEN yearly_consumption"
            " ELSE yearly_consumption_per_m2 END FROM pylovo.consumer_categories",
            (RESIDENTIAL,),
        ).fetchall()
        self._by_category: dict[str, float | None] = dict(rows)
        if household_wh is not None:
            self._by_category[RESIDENTIAL] = household_wh / WH_PER_KWH
        row = connection.execute(
            "SELECT generation_parameters -> 'load_calculation' FROM pylovo.version"
            " WHERE version_id = %s",
            (version,),
        ).fetchone()
        # A version without this snapshot is older than the load classes.
        parameters = (row[0] if row else None) or {}
        self._unclassified = parameters.get("unclassified_load_class")
        self._by_class: dict[str, dict[str, Any]] = {
            entry["load_class"]: entry
            for entry in parameters.get("load_classes", {}).get("classes", [])
        }

    def annual_kwh(self, building: Building, category: str) -> float:
        if category == RESIDENTIAL:
            return building.households * self._category_rate(category)
        area = building.nonresidential_floor_area
        entry = self._by_class.get(building.load_class or self._unclassified or "")
        if entry is None:
            return area * self._category_rate(category)
        large_from = entry["large_from_m2"]
        large = large_from is not None and area > large_from
        key = "yearly_consumption_per_m2"
        return area * float(entry[f"large_{key}" if large else key])

    def _category_rate(self, category: str) -> float:
        rate = self._by_category.get(category)
        if not rate:
            column = "yearly_consumption"
            if category != RESIDENTIAL:
                column += "_per_m2"
            advice = "Set it in the database"
            if category == RESIDENTIAL:
                advice += ", or write 'infdb: {household: 3500 kWh}' instead of 'infdb'"
            raise InfdbError(
                f"InfDB has no annual consumption for '{category}': "
                f"pylovo.consumer_categories.{column} is {rate}. {advice}."
            )
        return rate
