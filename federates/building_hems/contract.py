"""The messages the HEMS and its devices exchange: the device contract, in code.

Sign convention everywhere: positive power = consumption (a battery charging counts
as consumption). Every state carries `time`, the simulation time it was made for, so
a reader can tell how old it is.
"""

import json
from dataclasses import asdict, dataclass
from typing import TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class EnvelopeState:
    """What the house (the thermal envelope) reports for one step."""

    time: float
    house_load_w: float  # the house's own power, without the battery
    indoor_c: float
    reactive_var: float = 0.0  # the house's reactive power, passed on to the grid


@dataclass(frozen=True)
class BatteryState:
    """What the battery did in one step, and what it could still do."""

    time: float
    requested_w: float  # the request this answers, echoed back so the sender can check
    power_w: float  # what really flowed; the request cut to the limits
    soc: float  # 0 to 1, after the step
    max_charge_w: float  # most it could take in the next step
    max_discharge_w: float  # most it could give in the next step, as a positive number


@dataclass(frozen=True)
class Commands:
    """What a strategy asks the devices to do."""

    battery_request_w: float  # positive charges, negative discharges


def to_json(state: object) -> str:
    """A state as the JSON text federates exchange."""
    return json.dumps(asdict(state))  # type: ignore[call-overload]


def from_json(cls: type[T], text: str) -> T:
    """The state `cls` from JSON text; an unknown field raises."""
    return cls(**json.loads(text))
