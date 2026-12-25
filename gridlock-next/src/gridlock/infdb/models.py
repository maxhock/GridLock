"""The values exchanged between the core and the InfDB client."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class GridQuery:
    """Which pylovo grids to load: one grid, or every grid of a postcode."""

    plz: int
    kcid: int | None = None
    bcid: int | None = None
    version: str | None = None

    def __post_init__(self) -> None:
        if (self.kcid is None) != (self.bcid is None):
            raise ValueError(
                f"InfDB query for postcode {self.plz}: 'kcid' and 'bcid' identify a "
                "grid only together; give both or neither"
            )


@dataclass(frozen=True)
class InfdbGrid:
    """A downloaded pandapower net and the pylovo grid it is."""

    plz: int
    kcid: int
    bcid: int
    version: str
    path: Path
    stamp: str
    """Tells this grid from one generated later under the same version and ids."""

    @property
    def name(self) -> str:
        """The id of the grid within its version."""
        return f"{self.plz}_{self.kcid}_{self.bcid}"


@dataclass(frozen=True)
class GridSummary:
    """One line of the overview of a postcode."""

    version: str
    created: datetime
    kcid: int
    bcid: int
    transformer_kva: int | None
    buildings: int


@dataclass(frozen=True)
class LoadInfo:
    """A load of a net, as reported by the grid simulator's ``prepare``."""

    bus: int
    vn_kv: float
    name: str
    attributes: Mapping[str, Any]


@dataclass(frozen=True)
class Window:
    """The interval ``[start, end)``. Times without a zone are UTC, as in InfDB."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        for field in ("start", "end"):
            time: datetime = getattr(self, field)
            aware = time.replace(tzinfo=UTC) if time.tzinfo is None else time
            object.__setattr__(self, field, aware.astimezone(UTC))
        if self.end <= self.start:
            raise ValueError(f"empty window: {self.start} to {self.end}")


@dataclass(frozen=True)
class DemandSeries:
    """A CSV with the columns ``time`` (UTC, no zone suffix) and ``value``."""

    path: Path
    unit: str
