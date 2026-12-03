"""The simulated battery, a small class with the contract's methods.

A different implementation (OCHRE's own Battery, a lab battery) only has to offer the
same methods and return the same states from `contract.py`.
"""

import math

from contract import BatteryState


class Battery:
    """A simple battery: a power limit, a capacity, one efficiency, a state of charge.

    `answer` may be called several times in one step (the HEMS changing its mind); only
    `commit`, called when the next step starts, makes the last answer real.
    """

    def __init__(
        self,
        capacity_kwh: float,
        max_power_w: float,
        step_s: float,
        efficiency: float = 0.9,  # round trip
        soc: float = 0.5,
    ):
        self.capacity_j = capacity_kwh * 3.6e6
        self.max_power_w = max_power_w
        self.step_s = step_s
        self.one_way = math.sqrt(efficiency)
        self.soc = soc
        self._next_soc = soc

    def _limits_w(self, soc: float) -> tuple[float, float]:
        """Most it can take and give over one step, from this state of charge."""
        charge = (1 - soc) * self.capacity_j / (self.one_way * self.step_s)
        discharge = soc * self.capacity_j * self.one_way / self.step_s
        return min(charge, self.max_power_w), min(discharge, self.max_power_w)

    def answer(self, t: float, request_w: float) -> BatteryState:
        max_charge, max_discharge = self._limits_w(self.soc)
        power_w = max(-max_discharge, min(request_w, max_charge)) + 0.0  # no -0.0
        if power_w >= 0:
            stored_j = power_w * self.one_way * self.step_s
        else:
            stored_j = power_w * self.step_s / self.one_way
        self._next_soc = self.soc + stored_j / self.capacity_j
        next_charge, next_discharge = self._limits_w(self._next_soc)
        return BatteryState(
            t, request_w, power_w, self._next_soc, next_charge, next_discharge
        )

    def commit(self) -> None:
        self.soc = self._next_soc
