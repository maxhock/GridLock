"""Which buildings stand behind a load of a pylovo net.

pylovo gives every building vertex one bus and, per use category, one load that
carries ``consumer_vertex`` (= ``buildings_result.vertice_id``, not the street-side
``connection_point``) and ``category``. A building with homes above a shop therefore
feeds two loads, and buildings sharing a vertex share the loads.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.rows import class_row

from gridlock.infdb.database import require_columns
from gridlock.infdb.errors import InfdbError
from gridlock.infdb.grids import OLD_PYLOVO
from gridlock.infdb.models import InfdbGrid, LoadInfo

RESIDENTIAL = "Residential"
BUILDING_COLUMNS = (
    "objectid",
    "vertice_id",
    "households",
    "residential_floor_area",
    "nonresidential_floor_area",
    "nonresidential_use",
    "nonresidential_mv_direct",
    "residential_peak_load_in_kw",
    "nonresidential_peak_load_in_kw",
    "load_class",
)


@dataclass(frozen=True)
class LoadKey:
    """What identifies a load's buildings within a grid."""

    vertex: int
    category: str


@dataclass(frozen=True)
class Building:
    """A row of ``pylovo.buildings_result``; NULL areas and peaks are read as 0."""

    objectid: str
    vertice_id: int
    households: int
    residential_floor_area: float
    nonresidential_floor_area: float
    nonresidential_use: str | None
    nonresidential_mv_direct: bool
    residential_peak_load_in_kw: float
    nonresidential_peak_load_in_kw: float
    load_class: str | None

    def feeds(self, category: str) -> bool:
        """Tell whether pylovo gave this building a load of the category."""
        if category == RESIDENTIAL:
            return self.residential_peak_load_in_kw > 0 and self.households > 0
        return (
            self.nonresidential_use == category
            and self.nonresidential_peak_load_in_kw > 0
            and not self.nonresidential_mv_direct
        )

    def area_share(self, category: str) -> float:
        """Return the part of the gross floor area used by the category."""
        total = self.residential_floor_area + self.nonresidential_floor_area
        if total <= 0:
            raise InfdbError(f"InfDB building {self.objectid} has no floor area")
        area = (
            self.residential_floor_area
            if category == RESIDENTIAL
            else self.nonresidential_floor_area
        )
        return area / total


def load_keys(grid: InfdbGrid, loads: Mapping[int, LoadInfo]) -> dict[int, LoadKey]:
    """Read vertex and category from the loads of a downloaded net."""
    keys = {}
    unusable = []
    for index, load in loads.items():
        vertex = load.attributes.get("consumer_vertex")
        category = load.attributes.get("category")
        # pandapower keeps the vertex as a float, with NaN for "none".
        if vertex is None or math.isnan(vertex) or not isinstance(category, str):
            unusable.append(f"{index} ('{load.name}')")
        else:
            keys[index] = LoadKey(int(vertex), category)
    if unusable:
        raise InfdbError(
            f"InfDB grid {grid.name} version '{grid.version}': load(s) "
            f"{', '.join(unusable)} have no 'consumer_vertex' and 'category', so their "
            "buildings are unknown. Generate the grid again with a current pylovo."
        )
    return keys


def buildings_by_load(
    connection: psycopg.Connection[Any], grid: InfdbGrid, keys: Mapping[int, LoadKey]
) -> dict[int, list[Building]]:
    """Return the buildings feeding each load; a load without any is an error."""
    columns = {
        "grid_result": ("grid_result_id", "version_id", "plz", "kcid", "bcid"),
        "buildings_result": ("version_id", "grid_result_id", *BUILDING_COLUMNS),
    }
    require_columns(connection, "pylovo", columns, OLD_PYLOVO)
    with connection.cursor(row_factory=class_row(Building)) as cursor:
        buildings = cursor.execute(
            "SELECT b.objectid, b.vertice_id, coalesce(b.households, 0) AS households,"
            "  coalesce(b.residential_floor_area, 0) AS residential_floor_area,"
            "  coalesce(b.nonresidential_floor_area, 0) AS nonresidential_floor_area,"
            "  b.nonresidential_use, b.nonresidential_mv_direct, b.load_class,"
            "  coalesce(b.residential_peak_load_in_kw, 0)"
            "    AS residential_peak_load_in_kw,"
            "  coalesce(b.nonresidential_peak_load_in_kw, 0)"
            "    AS nonresidential_peak_load_in_kw"
            "  FROM pylovo.buildings_result b"
            "  JOIN pylovo.grid_result g USING (version_id, grid_result_id)"
            " WHERE g.version_id = %s AND g.plz = %s AND g.kcid = %s AND g.bcid = %s"
            "   AND b.vertice_id = ANY(%s)"
            " ORDER BY b.objectid",
            (
                *(grid.version, grid.plz, grid.kcid, grid.bcid),
                [key.vertex for key in keys.values()],
            ),
        ).fetchall()
    found = {
        index: [
            building
            for building in buildings
            if building.vertice_id == key.vertex and building.feeds(key.category)
        ]
        for index, key in keys.items()
    }
    empty = [
        f"{index} ({keys[index].category} at vertex {keys[index].vertex})"
        for index, matches in found.items()
        if not matches
    ]
    if empty:
        raise InfdbError(
            f"InfDB grid {grid.name} version '{grid.version}' has no buildings for "
            f"load(s) {', '.join(empty)}. If the grid was generated again since it was "
            f"downloaded, delete the cached net {grid.path}."
        )
    return found
