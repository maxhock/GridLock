"""The house as a GridLock device."""

import math
from collections.abc import Mapping
from datetime import datetime

import numpy as np
from gridlock_sdk import Context, Model, Value

from gridlock_house.building import build, exogenous, roll


class House(Model):
    """Household electricity plus a heat pump that keeps the building warm.

    Nothing the co-simulation sends reaches a house, so its whole trajectory follows
    from its series. It is therefore rolled out once, as far past the end of the run as
    the forecast of the last step reaches: every forecast is a window of that
    trajectory, exactly what simulating ahead from the current state gives, without
    repeating the work.
    """

    def __init__(self, context: Context) -> None:
        """Build the house and simulate its trajectory."""
        super().__init__(context)
        config = context.config
        rows = context.series_steps
        weather, household = (
            {name: np.asarray(column[:rows]) for name, column in table.items()}
            for table in (context.series["weather"], context.series["household"])
        )
        building = build(config, ambient_c=weather["temp_air_c"][0])
        exo = exogenous(config, weather, household)
        self._household_w = household["power_w"]
        self._trace = roll(building, exo, context.clock.step_s)
        self._p_w = (
            self._household_w
            + self._trace.heat_pump_w
            + self._trace.cooling_electrical_w
        )
        self._q_per_p = math.tan(math.acos(config["power_factor"]))
        self._step = 0

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Publish the net draw of the coming steps, if somebody listens."""
        self._step = step
        if "state" not in self.context.outputs:
            return {}
        window = self._p_w[step : step + self.context.forecast_steps]
        return {"state": {"kind": "forecast", "forecast_w": window.tolist()}}

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Return the power drawn in this step."""
        p_w = float(self._p_w[self._step])
        return {"p_w": p_w, "q_var": p_w * self._q_per_p}

    def end_step(self) -> Mapping[str, float]:
        """Record where the power went and how warm the house is now."""
        step, trace = self._step, self._trace
        return {
            "household_w": self._household_w[step],
            "heat_pump_w": trace.heat_pump_w[step],
            "heating_thermal_w": trace.heating_w[step],
            "cooling_electrical_w": trace.cooling_electrical_w[step],
            "cooling_thermal_w": trace.cooling_w[step],
            "room_temperature_c": trace.air_c[step],
            "wall_temperature_c": trace.wall_c[step],
        }
