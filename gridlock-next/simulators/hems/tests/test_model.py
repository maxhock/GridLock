from datetime import datetime

import numpy as np
import pytest
from gridlock_hems import Hems
from gridlock_sdk import Clock, Context, simulate

START = datetime(2023, 6, 1)


def context(steps=48, step_s=3600.0, tariff=None, **config):
    values = {
        "controls": ["battery"],
        "strategy": "mpc",
        "horizon": 24,
        "import_price_eur_per_kwh": None if tariff is not None else 0.3,
        "export_price_eur_per_kwh": 0.08,
        "max_import": None,
        **config,
    }
    return Context(
        name="house/hems",
        config=values,
        clock=Clock(START, step_s, steps),
        forecast_steps=values["horizon"],
        series={} if tariff is None else {"tariff": {"import_price": tariff}},
    )


def battery(energy_wh=2500.0):
    return {
        "kind": "storage",
        "energy_wh": energy_wh,
        "min_energy_wh": 500.0,
        "max_energy_wh": 8000.0,
        "max_charge_w": 4000.0,
        "max_discharge_w": 4000.0,
        "rated_charge_w": 4000.0,
        "rated_discharge_w": 4000.0,
        "charge_efficiency": 0.95,
        "discharge_efficiency": 0.95,
    }


def forecast(values):
    return {"kind": "forecast", "forecast_w": [float(v) for v in values]}


def home(hours):
    """Return load and PV of a home, the PV negative as published."""
    hour = np.arange(hours)
    load = 400 + 900 * np.exp(-(((hour % 24) - 19) ** 2) / 6)
    pv = -4000 * np.maximum(0, np.sin((hour % 24 - 6) / 12 * np.pi))
    # Every third day is dark, so storing today for tomorrow matters.
    return load, np.where(hour // 24 % 3 == 1, 0.1 * pv, pv)


def run_closed_loop(ctx):
    """Let the controller drive a battery; return set points, grid W and energy Wh."""
    load, pv = home(ctx.clock.steps + ctx.forecast_steps - 1)
    model = Hems(ctx)
    energy = 500.0
    setpoints, grid, stored = [], [], []
    for step in range(ctx.clock.steps):
        window = slice(step, step + ctx.forecast_steps)
        model.begin_step(step, ctx.clock.time(step))
        inputs = {
            "site/state": forecast(load[window]),
            "pv/state": forecast(pv[window]),
            "battery/state": battery(energy),
        }
        setpoint = model.solve(inputs)["battery/setpoint_w"]
        assert abs(setpoint) <= 4000.001
        efficient = setpoint * 0.95 if setpoint > 0 else setpoint / 0.95
        energy += efficient * ctx.clock.step_h
        assert 499.99 <= energy <= 8000.01
        setpoints.append(setpoint)
        grid.append(load[step] + pv[step] + setpoint)
        assert model.end_step()["planned_grid_w"] == pytest.approx(grid[-1])
        stored.append(energy)
    return np.array(setpoints), np.array(grid), np.array(stored)


def cost_eur(grid_w, energy_wh, prices):
    """Return the bill, crediting stored energy so that emptying it is no saving."""
    price = np.where(grid_w > 0, prices[: len(grid_w)], 0.08)
    credit = 0.95 * prices.mean() * energy_wh[-1]
    return (price @ grid_w - credit) / 1000


def test_mpc_beats_self_consumption_with_a_dynamic_tariff():
    hour = np.arange(144 + 24 - 1)
    tariff = 0.3 + 0.15 * np.cos((hour % 24 - 19) / 12 * np.pi)
    _, mpc_grid, mpc_energy = run_closed_loop(context(144, tariff=tariff))
    _, rule_grid, rule_energy = run_closed_loop(
        context(144, strategy="self_consumption")
    )

    mpc = cost_eur(mpc_grid, mpc_energy, tariff)
    rule = cost_eur(rule_grid, rule_energy, tariff)
    assert mpc < rule - 0.1


def test_mpc_is_self_consumption_at_a_constant_price():
    mpc, _, _ = run_closed_loop(context(72))
    rule, _, _ = run_closed_loop(context(72, strategy="self_consumption"))

    assert mpc == pytest.approx(rule, abs=0.01)


@pytest.mark.parametrize("strategy", ["mpc", "self_consumption"])
def test_solve_is_repeatable_and_follows_surplus_and_load(strategy):
    load, pv = home(26)
    states = {"site/state": forecast(load), "pv/state": forecast(-9999 * (pv < 0))}

    def inputs(step, early):
        surplus = forecast([-2000.0] * 24 if step == 0 else [1000.0] * 24)
        return {**states, "pv/state": surplus, "battery/state": battery()}

    charge, discharge = (
        result.outputs["battery/setpoint_w"]
        for result in simulate(Hems, context(2, strategy=strategy), inputs)
    )
    assert charge == pytest.approx(2000 - load[0])
    assert discharge == pytest.approx(-(1000 + load[0]))


def test_tariff_follows_the_step():
    # Expensive in hour 1 of the run only: hour 0 must see it coming.
    tariff = np.array([0.2, 0.6, 0.2, 0.2])
    ctx = context(2, horizon=3, tariff=tariff)

    def inputs(step, early):
        return {
            "site/state": forecast([1000.0] * 3),
            "battery/state": battery(500.0 if step == 0 else 2000.0),
        }

    before, during = simulate(Hems, ctx, inputs)
    assert before.outputs["battery/setpoint_w"] > 1000
    assert during.outputs["battery/setpoint_w"] == pytest.approx(-1000)


def test_self_consumption_shares_surplus_between_storages():
    ctx = context(1, strategy="self_consumption", controls=["a", "b"], horizon=1)
    (result,) = simulate(
        Hems,
        ctx,
        lambda step, early: {
            "site/state": forecast([-5000.0]),
            "a/state": battery(8000.0 - 950.0),
            "b/state": battery(500.0),
        },
    )
    assert result.outputs["a/setpoint_w"] == pytest.approx(1000)
    assert result.outputs["b/setpoint_w"] == pytest.approx(4000)
    assert result.recorded["planned_grid_w"] == pytest.approx(0)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"controls": []}, "lists no storage"),
        ({"import_price_eur_per_kwh": None}, "exactly one of 'tariff'"),
        ({"import_price_eur_per_kwh": 0.3, "tariff": [0.3] * 72}, "exactly one of"),
        ({"export_price_eur_per_kwh": None}, "needs 'export_price_eur_per_kwh'"),
    ],
)
def test_refuses_an_inconsistent_configuration(config, message):
    with pytest.raises(ValueError, match=f"house/hems.*{message}"):
        Hems(context(**config))


@pytest.mark.parametrize(
    ("states", "message"),
    [
        ({"battery/state": forecast([0] * 24)}, "'battery': it reports forecast"),
        ({}, "'battery': it reports nothing"),
        ({"battery/state": battery(), "other/state": battery()}, "'other' is not in"),
        ({"battery/state": battery(), "ev/state": {"kind": "ev"}}, "unknown kind"),
        ({"battery/state": battery(), "pv/state": forecast([0] * 5)}, "forecasts 5"),
    ],
)
def test_refuses_states_it_cannot_plan_with(states, message):
    model = Hems(context())
    model.begin_step(0, START)
    with pytest.raises(ValueError, match=message):
        model.solve(states)
