"""What a controller knows about a storage."""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any, Self


@dataclass(frozen=True)
class Storage:
    """A storage as described by its `state` message.

    `max_charge_w` and `max_discharge_w` hold for the current step only: they are 0 when
    the storage is full or empty now. What it can do later is bounded by the rated power
    and by the energy it will hold then.
    """

    energy_wh: float
    min_energy_wh: float
    max_energy_wh: float
    max_charge_w: float
    max_discharge_w: float
    rated_charge_w: float
    rated_discharge_w: float
    charge_efficiency: float
    discharge_efficiency: float

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> Self:
        """Read a `state` message of kind `storage`."""
        return cls(**{field.name: float(state[field.name]) for field in fields(cls)})
