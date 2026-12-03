"""A strategy decides what the devices should do. It is the part you swap.

It sees the latest states and returns commands. It does not talk to devices, read
links or know about time steps; the Hems does that.
"""

from typing import Protocol

from contract import BatteryState, Commands, EnvelopeState


class Strategy(Protocol):
    def decide(
        self, envelope: EnvelopeState | None, battery: BatteryState | None
    ) -> Commands: ...


class BandStrategy:
    """Keep the power at the meter inside a band, with the battery.

    This is the rule of OCHRE's aggregator (ochre/bin/run_cosimulation.py). The meter
    is house + battery, so the battery has to make up the difference. For a single
    target power, give min = max.
    """

    def __init__(self, min_w: float, max_w: float):
        if min_w > max_w:
            raise ValueError(f"min {min_w} W is above max {max_w} W")
        self.min_w = min_w
        self.max_w = max_w

    def decide(
        self, envelope: EnvelopeState | None, battery: BatteryState | None
    ) -> Commands:
        if envelope is None:  # nothing known about the house yet: do nothing
            return Commands(0.0)
        return Commands(
            battery_request_w(envelope.house_load_w, self.min_w, self.max_w)
        )


def battery_request_w(house_load_w: float, min_w: float, max_w: float) -> float:
    """Battery power (+ charge) that brings house + battery back into [min_w, max_w]."""
    if house_load_w > max_w:
        return max_w - house_load_w  # negative: discharge
    if house_load_w < min_w:
        return min_w - house_load_w  # positive: charge
    return 0.0


STRATEGIES = {"band": BandStrategy}


def make_strategy(spec: dict) -> Strategy:
    """The strategy an experiment names, e.g. `{"name": "band", "min_w": 350, "max_w": 350}`."""
    name = spec.get("name")
    if name not in STRATEGIES:
        raise ValueError(f"Unknown HEMS strategy {name!r}; known: {sorted(STRATEGIES)}")
    arguments = {key: value for key, value in spec.items() if key != "name"}
    return STRATEGIES[name](**arguments)
