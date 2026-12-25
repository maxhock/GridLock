"""The battery as a GridLock device."""

from collections.abc import Mapping
from datetime import datetime

from gridlock_sdk import Context, Model, Value

from gridlock_battery.pack import Pack, PackStep


class Battery(Model):
    """A battery that follows `setpoint_w` as far as its cells and converter allow."""

    def __init__(self, context: Context) -> None:
        """Check the configuration and build the pack."""
        super().__init__(context)
        config = context.config
        self._soc_limits = (config["min_soc"], config["max_soc"])
        low, high = self._soc_limits
        if not (low < high and low <= config["initial_soc"] <= high):
            raise ValueError(
                f"{context.name}: needs min_soc <= initial_soc <= max_soc and "
                f"min_soc < max_soc, got min_soc={low}, "
                f"initial_soc={config['initial_soc']}, max_soc={high}"
            )
        size = (config["capacity"], config["power"], config["efficiency"])
        self._pack = Pack(*size, config["initial_soc"], self._soc_limits)
        self._efficiencies = _rated_efficiencies(context.name, Pack(*size, soc=0.5))
        self._step: PackStep

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Announce the stored energy, the powers of this step and the rated ones."""
        if "state" not in self.context.outputs:
            return {}
        pack = self._pack
        rated, duration = pack.rated_power_w, self.context.clock.step_s
        low, high = self._soc_limits
        charge_efficiency, discharge_efficiency = self._efficiencies
        return {
            "state": {
                "kind": "storage",
                "energy_wh": pack.energy_wh(pack.soc),
                "min_energy_wh": pack.energy_wh(low),
                "max_energy_wh": pack.energy_wh(high),
                "max_charge_w": abs(pack.attempt(rated, duration).power_w),
                "max_discharge_w": abs(pack.attempt(-rated, duration).power_w),
                "rated_charge_w": rated,
                "rated_discharge_w": rated,
                "charge_efficiency": charge_efficiency,
                "discharge_efficiency": discharge_efficiency,
            }
        }

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Follow the set point, or idle when no controller is wired."""
        setpoint = inputs["setpoint_w"] if "setpoint_w" in self.context.inputs else 0.0
        self._step = self._pack.attempt(setpoint, self.context.clock.step_s)
        return {"p_w": self._step.power_w, "q_var": 0.0}

    def end_step(self) -> Mapping[str, float]:
        """Commit the step; record the state of charge at its end and the losses."""
        self._pack.commit(self._step)
        return {
            "soc": self._pack.soc,
            "energy_wh": self._pack.energy_wh(self._pack.soc),
            "loss_w": self._step.power_w - self._step.stored_w,
        }


def _rated_efficiencies(name: str, half_full: Pack) -> tuple[float, float]:
    """Return the charge and discharge efficiency at rated power, cells included.

    Resistive losses grow with power, so these are the worst case: a plan made with
    them never finds less energy in the battery than it counted on.
    """
    rated = half_full.rated_power_w
    # One second, so that only the power limits of the cells matter, not their energy.
    charge = half_full.attempt(rated, 1.0)
    discharge = half_full.attempt(-rated, 1.0)
    possible = min(charge.power_w, -discharge.power_w)
    if possible < rated * (1 - 1e-6):
        raise ValueError(
            f"{name}: power {rated:.0f} W is too high for a capacity of "
            f"{half_full.capacity_wh:.0f} Wh, whose cells manage {possible:.0f} W"
        )
    return charge.stored_w / charge.power_w, discharge.power_w / discharge.stored_w
