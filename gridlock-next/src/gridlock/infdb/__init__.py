"""Read-only client for InfDB: pylovo grids, demand series and annual energy.

Every function takes a cache directory. A cached result is reused without a
connection as soon as the pylovo version is known, i.e. for a query that pins it
and for everything looked up from an :class:`InfdbGrid`. A query without a version
always asks the database which version is the newest, and downloads a grid again that
was generated anew under the same version. A pinned version is never compared with
the database.

Reuse is logged with the date of the download, because InfDB does not version
everything: a manual load edit in pylovo, a new consumer category value or another
ro-heat run changes data under the same key. Delete the cache directory to refresh.
"""

from gridlock.infdb.demand import fetch_demand
from gridlock.infdb.electricity import annual_electricity
from gridlock.infdb.errors import InfdbError
from gridlock.infdb.grids import fetch_grids, list_grids
from gridlock.infdb.models import (
    DemandSeries,
    GridQuery,
    GridSummary,
    InfdbGrid,
    LoadInfo,
    Window,
)

__all__ = [
    "DemandSeries",
    "GridQuery",
    "GridSummary",
    "InfdbError",
    "InfdbGrid",
    "LoadInfo",
    "Window",
    "annual_electricity",
    "fetch_demand",
    "fetch_grids",
    "list_grids",
]
