"""The controller with a battery whose announced power depends on its energy."""

from datetime import datetime

import numpy as np
import pytest
from gridlock_hems import Hems
from gridlock_sdk import Clock, Context

HOURS = np.arange(72)
PEAK_LOAD_W = np.where(HOURS % 24 == 18, 4000.0, 400.0)
PEAK_PRICE = np.where(HOURS % 24 == 18, 0.6, 0.3)
RATED_W = 4000.0
MIN_WH, MAX_WH = 740.0, 8000.0
EFFICIENCY = 0.94


class StandInBattery:
    """Announces what the `battery` simulator does for 8 kWh and 4 kW.

    SimSES gives the rated power while there is energy or room for the whole step and
    in proportion to it otherwise, so 0 W when empty (tried at 15 min and 1 h).
    """

    def __init__(self, energy_wh, step_h):
        self.energy_wh = energy_wh
        self._step_h = step_h

    def state(self):
        room_w = (MAX_WH - self.energy_wh) / EFFICIENCY / self._step_h
        stock_w = (self.energy_wh - MIN_WH) * EFFICIENCY / self._step_h
        return {
            "kind": "storage",
            "energy_wh": self.energy_wh,
            "min_energy_wh": MIN_WH,
            "max_energy_wh": MAX_WH,
            "max_charge_w": min(RATED_W, max(room_w, 0.0)),
            "max_discharge_w": min(RATED_W, max(stock_w, 0.0)),
            "rated_charge_w": RATED_W,
            "rated_discharge_w": RATED_W,
            "charge_efficiency": EFFICIENCY,
            "discharge_efficiency": EFFICIENCY,
        }

    def follow(self, setpoint_w):
        limits = self.state()
        power_w = np.clip(
            setpoint_w, -limits["max_discharge_w"], limits["max_charge_w"]
        )
        stored_w = power_w * EFFICIENCY if power_w > 0 else power_w / EFFICIENCY
        self.energy_wh += stored_w * self._step_h
        return power_w


def grid_w(energy_wh, step_s, load_w=PEAK_LOAD_W, price=PEAK_PRICE, max_import=None):
    """Return the grid draw of the first 48 h, one row per hour."""
    per_hour = int(3600 / step_s)
    horizon = 24 * per_hour
    load_w = np.repeat(load_w, per_hour)
    context = Context(
        name="home/hems",
        config={
            "controls": ["battery"],
            "strategy": "mpc",
            "horizon": horizon,
            "import_price_eur_per_kwh": None,
            "export_price_eur_per_kwh": 0.08,
            "max_import": max_import,
        },
        clock=Clock(datetime(2023, 1, 1), step_s, 48 * per_hour),
        forecast_steps=horizon,
        series={"tariff": {"import_price": np.repeat(price, per_hour).tolist()}},
    )
    hems, battery = Hems(context), StandInBattery(energy_wh, context.clock.step_h)
    drawn = []
    for step in range(context.clock.steps):
        hems.begin_step(step, context.clock.time(step))
        ahead = load_w[step : step + horizon].tolist()
        setpoints = hems.solve(
            {
                "site/state": {"kind": "forecast", "forecast_w": ahead},
                "battery/state": battery.state(),
            }
        )
        drawn.append(load_w[step] + battery.follow(setpoints["battery/setpoint_w"]))
    return np.reshape(drawn, (48, per_hour))


@pytest.mark.parametrize("step_s", [900.0, 3600.0])
@pytest.mark.parametrize("energy_wh", [MIN_WH, 3000.0, MAX_WH])
def test_the_import_limit_is_kept_from_any_state_of_charge(energy_wh, step_s):
    # An empty battery announces that it cannot discharge now. Planned as if that were
    # so all day, it was never charged and both peaks reached the grid in full.
    drawn = grid_w(energy_wh, step_s, price=np.full(72, 0.3), max_import=2000.0)
    assert drawn.max() == pytest.approx(2000, abs=1)


@pytest.mark.parametrize("step_s", [900.0, 3600.0])
@pytest.mark.parametrize("energy_wh", [MIN_WH, 3000.0, MAX_WH])
def test_every_dear_hour_is_supplied_from_the_battery(energy_wh, step_s):
    drawn = grid_w(energy_wh, step_s)
    assert drawn[[18, 42]] == pytest.approx(0, abs=1)


@pytest.mark.parametrize("step_s", [900.0, 3600.0])
def test_a_full_battery_plans_to_be_charged_again(step_s):
    # Dear now, cheap for hours, then dear for longer than the battery lasts. What is
    # sold off now can be bought back only if the full battery expects to charge.
    price = np.full(72, 0.6)
    price[2:16] = 0.1
    load_w = np.full(72, 1500.0)
    drawn = grid_w(MAX_WH, step_s, load_w, price)
    assert drawn[:2] == pytest.approx(0, abs=1)
    assert drawn[2:16].sum() / len(drawn[0]) > 14 * 1500 + 3000
