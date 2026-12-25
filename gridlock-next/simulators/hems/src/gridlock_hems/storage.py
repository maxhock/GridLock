"""What a controller knows about a storage."""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any, Self


@dataclass(frozen=True)
class Storage:
    """A storage as described by its `state` message."""

    energy_wh: float
    min_energy_wh: float
    max_energy_wh: float
    max_charge_w: float
    max_discharge_w: float
    charge_efficiency: float
    discharge_efficiency: float

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> Self:
        """Read a `state` message of kind `storage`."""
        return cls(**{field.name: float(state[field.name]) for field in fields(cls)})
