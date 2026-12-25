"""A SimSES battery system of any size whose steps can be tried before they count."""

from copy import copy
from dataclasses import dataclass
from functools import cache
from itertools import accumulate, pairwise

from simses.battery import Battery as SimsesBattery
from simses.battery.state import BatteryState
from simses.converter import Converter
from simses.interpolation import interp1d_scalar
from simses.model.cell.sony_lfp import SonyLFP
from simses.model.converter.fix_efficiency import FixedEfficiency

CELLS_IN_SERIES = 16  # 51.2 V nominal, the usual low-voltage home storage
TEMPERATURE_C = 25.0

_CURVE_POINTS = 1001


@dataclass(frozen=True)
class PackStep:
    """What one step would do to the pack; positive power charges."""

    power_w: float
    stored_w: float
    after: BatteryState


class Pack:
    """LFP cells behind an AC/DC converter with a fixed efficiency."""

    def __init__(
        self,
        capacity_wh: float,
        power_w: float,
        efficiency: float,
        soc: float,
        soc_limits: tuple[float, float] = (0.0, 1.0),
    ) -> None:
        """Size the pack so that it stores `capacity_wh` between empty and full.

        The number of parallel strings may be fractional: that scales the cell to the
        capacity asked for instead of rounding it to whole cells.
        """
        self.capacity_wh = capacity_wh
        self.rated_power_w = power_w
        _, cell_energy_wh = _cell_energy_curve()
        strings = capacity_wh / (CELLS_IN_SERIES * cell_energy_wh[-1])
        self._battery = SimsesBattery(
            _cell(),
            (CELLS_IN_SERIES, strings),
            {"start_soc": soc, "start_T": TEMPERATURE_C},
            soc_limits=soc_limits,
        )
        self._converter = Converter(FixedEfficiency(efficiency), power_w, self._battery)

    @property
    def soc(self) -> float:
        """Return the state of charge."""
        return self._battery.state.soc

    def energy_wh(self, soc: float) -> float:
        """Return the energy stored at a state of charge."""
        socs, energies = _cell_energy_curve()
        return self.capacity_wh * interp1d_scalar(soc, socs, energies) / energies[-1]

    def attempt(self, power_w: float, duration_s: float) -> PackStep:
        """Simulate one step at an AC power, cut to what is possible, and undo it."""
        before = self._battery.state
        self._battery.state = after = copy(before)
        try:
            self._converter.step(power_w, duration_s)
        finally:
            self._battery.state = before
        return PackStep(
            # Not `converter.state.power`: the converter ignores a battery that falls
            # short by less than 1 %, which would create or destroy energy.
            power_w=self._converter.dc_to_ac(after.power),
            stored_w=_resting_voltage(after) * after.i,
            after=after,
        )

    def commit(self, step: PackStep) -> None:
        """Make an attempted step the pack's present state."""
        self._battery.state = step.after


def _resting_voltage(state: BatteryState) -> float:
    # SimSES adds the hysteresis voltage with the same sign in both directions, so it
    # is stored energy, not loss. Counted as loss, discharging gently would gain energy.
    return state.ocv + state.hys


@cache
def _cell() -> SonyLFP:
    # The cell reads its curves from CSV files and holds no state: share one.
    return SonyLFP()


@cache
def _cell_energy_curve() -> tuple[list[float], list[float]]:
    """Return states of charge and the energy in Wh one cell stores at each."""
    cell = _cell()
    socs = [i / (_CURVE_POINTS - 1) for i in range(_CURVE_POINTS)]
    volts = [
        _resting_voltage(
            SimsesBattery(
                cell, (1, 1), {"start_soc": soc, "start_T": TEMPERATURE_C}
            ).state
        )
        for soc in socs
    ]
    charge_ah = cell.electrical.nominal_capacity / (_CURVE_POINTS - 1)
    slices = (charge_ah * (low + high) / 2 for low, high in pairwise(volts))
    return socs, list(accumulate(slices, initial=0.0))
