"""The load model."""

import math
from collections.abc import Mapping
from datetime import datetime

import numpy as np
from gridlock_sdk import Context, Model, Value

from gridlock_profile_load.standard import unit_power


class ProfileLoad(Model):
    """A load whose power is known in advance and independent of voltage."""

    def __init__(self, context: Context) -> None:
        """Compute the power of every step of the run and its forecast."""
        super().__init__(context)
        scale = context.config["scale"]
        if context.config["standard_profile"] is not None:
            active, reactive = _standard_power(context)
        else:
            profile = context.series["profile"]
            active = np.asarray(profile["power_w"])
            reactive = np.asarray(profile["reactive_power_var"])
        self._p_w = active * scale
        self._q_var = reactive * scale
        self._step = 0

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Select the step; tell a controller the power ahead if it listens."""
        self._step = step
        if "state" not in self.context.outputs:
            return {}
        ahead = self._p_w[step : step + self.context.forecast_steps]
        return {"state": {"kind": "forecast", "forecast_w": ahead.tolist()}}

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Return the power of the current step."""
        return {
            "p_w": float(self._p_w[self._step]),
            "q_var": float(self._q_var[self._step]),
        }


def _standard_power(context: Context) -> tuple[np.ndarray, np.ndarray]:
    """Return active and reactive power of a standard load profile."""
    config, clock = context.config, context.clock
    per_wh = unit_power(
        config["standard_profile"],
        clock.start,
        clock.step_s,
        clock.steps + context.forecast_steps,
    )
    active = per_wh * config["annual_energy"]
    power_factor = config["power_factor"]
    if power_factor is None:
        return active, np.zeros_like(active)
    return active, active * math.tan(math.acos(power_factor))
