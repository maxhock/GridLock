from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
import yaml
from gridlock_house import House
from gridlock_house.building import build, count_substeps, exogenous
from gridlock_sdk import Clock, Context, simulate
from scipy.linalg import expm

MANIFEST = yaml.safe_load((Path(__file__).parents[1] / "simulator.yaml").read_text())
SCALE = {"W": 1.0, "MJ/K": 1e6, "K/W": 1.0, "m^2": 1.0, "m^3": 1.0}


def default(field):
    """What the core passes for an unset field."""
    value = field.get("default")
    if field["kind"] != "quantity" or value is None:
        return value
    number, unit = value.split()
    return float(number) * SCALE[unit]


DEFAULTS = {
    name: default(field)
    for name, field in MANIFEST["config"].items()
    if field["kind"] != "series"
}


def context(
    steps=24,
    step_s=900.0,
    forecast_steps=0,
    temp=0.0,
    ghi=0.0,
    wind=1.0,
    power=400.0,
    gains=0.0,
    **config,
):
    rows = steps + max(forecast_steps - 1, 0)

    def column(value):
        return np.broadcast_to(value, rows).tolist()

    return Context(
        name="house",
        config={**DEFAULTS, "heat_pump_power": 3000.0, **config},
        clock=Clock(datetime(2023, 1, 1), step_s, steps),
        forecast_steps=forecast_steps,
        series={
            "weather": {
                "temp_air_c": column(temp),
                "ghi_w_m2": column(ghi),
                "wind_speed_m_s": column(wind),
            },
            "household": {"power_w": column(power), "internal_gains_w": column(gains)},
        },
        outputs=frozenset({"p_w", "q_var"} | ({"state"} if forecast_steps else set())),
    )


def recorded(results, quantity):
    return np.array([r.recorded[quantity] for r in results])


def exact(config, *, temp, wind, heat_w, start, step_s, steps, gain=0.0, target=0.0):
    """Closed-form temperatures of the two-node network, written down independently.

    `gain` (W/K) is a proportional heater working towards `target`. The state gets the
    constant 1 and the integral of the air temperature appended.
    """
    c_air, c_wall = config["air_capacity"], config["wall_capacity"]
    g_aw = 1 / config["resistance_air_wall"]
    g_wa = 1 / config["resistance_wall_ambient"]
    air_changes = config["infiltration_base"] + config["infiltration_wind"] * wind
    g_aa = 1 / config["resistance_window"] + air_changes * config["volume"] / 3.0
    heat_air, heat_wall = heat_w
    system = np.array(
        [
            [
                -(g_aw + g_aa + gain) / c_air,
                g_aw / c_air,
                (g_aa * temp + heat_air + gain * target) / c_air,
                0,
            ],
            [
                g_aw / c_wall,
                -(g_aw + g_wa) / c_wall,
                (g_wa * temp + heat_wall) / c_wall,
                0,
            ],
            [0, 0, 0, 0],
            [1, 0, 0, 0],
        ]
    )
    propagator = expm(system * step_s)
    state = np.array([*start, 1.0, 0.0])
    air, wall, mean_air = [], [], []
    for _ in range(steps):
        before = state[3]
        state = propagator @ state
        air.append(state[0])
        wall.append(state[1])
        mean_air.append((state[3] - before) / step_s)
    return np.array(air), np.array(wall), np.array(mean_air)


def equilibrium_wall(config, air, ambient):
    g_aw = 1 / config["resistance_air_wall"]
    g_wa = 1 / config["resistance_wall_ambient"]
    return (g_aw * air + g_wa * ambient) / (g_aw + g_wa)


@pytest.mark.parametrize("step_s", [900.0, 3600.0])
def test_unheated_house_follows_the_analytic_solution(step_s):
    ctx = context(
        steps=48,
        step_s=step_s,
        temp=-5.0,
        ghi=200.0,
        wind=3.0,
        power=500.0,
        gains=100.0,
        heat_pump_power=0.0,
        infiltration_stack=0.0,
    )
    solar = 4.0 * 200.0
    air, wall, _ = exact(
        ctx.config,
        temp=-5.0,
        wind=3.0,
        heat_w=(0.3 * solar + 0.8 * 500.0 + 100.0, 0.7 * solar),
        start=(21.0, equilibrium_wall(ctx.config, 21.0, -5.0)),
        step_s=step_s,
        steps=48,
    )
    results = simulate(House, ctx)
    assert recorded(results, "room_temperature_c") == pytest.approx(air, abs=0.02)
    assert recorded(results, "wall_temperature_c") == pytest.approx(wall, abs=0.02)
    assert air[-1] < 16  # the case is a real transient, not an equilibrium


@pytest.mark.parametrize("step_s", [900.0, 3600.0])
def test_heated_house_follows_the_analytic_solution(step_s):
    ctx = context(
        steps=48, step_s=step_s, temp=2.0, power=0.0, cop=3.0, infiltration_stack=0.0
    )
    gain = 3000.0 * 3.0 / 2.0  # full heat over the 2 K wide band
    air, _, mean_air = exact(
        ctx.config,
        temp=2.0,
        wind=1.0,
        heat_w=(0.0, 0.0),
        start=(21.0, equilibrium_wall(ctx.config, 21.0, 2.0)),
        step_s=step_s,
        steps=48,
        gain=gain,
        target=22.0,
    )
    results = simulate(House, ctx)
    heat = recorded(results, "heating_thermal_w")
    assert recorded(results, "room_temperature_c") == pytest.approx(air, abs=0.005)
    assert heat == pytest.approx(gain * (22.0 - mean_air), rel=0.01)
    assert recorded(results, "heat_pump_w") == pytest.approx(heat / 3.0)


def test_steady_heating_covers_exactly_the_losses():
    ctx = context(steps=24 * 20, step_s=3600.0, temp=-10.0, wind=2.0, power=0.0, cop=3)
    last = simulate(House, ctx)[-1].recorded
    air = last["room_temperature_c"]
    delta = air + 10.0
    infiltration = (0.1 + 0.011 * delta + 0.034 * 2.0) * 400.0 / 3.0
    losses = (1 / 0.012 + 1 / 0.025 + infiltration) * delta
    assert last["heating_thermal_w"] == pytest.approx(losses, rel=1e-4)


def test_comfort_is_kept_in_cold_weather():
    results = simulate(House, context(steps=96 * 3, temp=-10.0, heat_pump_power=4000.0))
    air = recorded(results, "room_temperature_c")
    assert air.min() >= 20.0
    assert air.max() <= 22.0


def test_undersized_heat_pump_runs_at_its_limit_and_the_house_cools():
    results = simulate(House, context(steps=96 * 3, temp=-10.0, heat_pump_power=500.0))
    assert recorded(results, "heat_pump_w")[-1] == pytest.approx(500.0)
    assert recorded(results, "room_temperature_c")[-1] < 19.0


def test_cooling_removes_heat_and_draws_power():
    hot = {"temp": 35.0, "ghi": 600.0, "initial_temperature_c": 26.0}
    passive = simulate(House, context(steps=96, **hot))
    cooled = simulate(
        House, context(steps=96, cooling_power=3000.0, cooling_cop=4.0, **hot)
    )
    assert recorded(passive, "room_temperature_c")[-1] > 30.0
    assert recorded(cooled, "room_temperature_c").max() <= 27.0
    electrical = recorded(cooled, "cooling_electrical_w")
    assert electrical[-1] > 100.0
    assert recorded(cooled, "cooling_thermal_w") == pytest.approx(-4.0 * electrical)
    assert recorded(cooled, "heat_pump_w").max() == 0.0


def test_net_draw_is_the_sum_of_its_parts():
    power = np.linspace(100.0, 900.0, 24)
    ctx = context(power=power, cooling_power=1000.0, power_factor=0.9)
    for step, result in enumerate(simulate(House, ctx)):
        parts = ("household_w", "heat_pump_w", "cooling_electrical_w")
        assert result.recorded["household_w"] == pytest.approx(power[step])
        p_w = result.outputs["p_w"]
        assert p_w == pytest.approx(sum(result.recorded[part] for part in parts))
        assert p_w / np.hypot(p_w, result.outputs["q_var"]) == pytest.approx(0.9)
        assert result.outputs["q_var"] > 0


def test_default_cop_falls_with_the_outdoor_temperature():
    def cop(temp):
        last = simulate(House, context(temp=temp))[-1].recorded
        return last["heating_thermal_w"] / last["heat_pump_w"]

    assert cop(-10.0) == pytest.approx(2.5)
    assert cop(5.0) == pytest.approx(3.25)


def test_new_weather_acts_from_the_first_instant_of_its_step():
    config = {"heat_pump_power": 0.0, "infiltration_stack": 0.0}
    ctx = context(steps=2, temp=[20.0, 0.0], power=0.0, **config)
    state = (21.0, equilibrium_wall(ctx.config, 21.0, 20.0))
    expected = []
    for temp in (20.0, 0.0):
        air, wall, _ = exact(
            ctx.config,
            temp=temp,
            wind=1.0,
            heat_w=(0.0, 0.0),
            start=state,
            step_s=900.0,
            steps=1,
        )
        state = (air[0], wall[0])
        expected.append(air[0])
    air = recorded(simulate(House, ctx), "room_temperature_c")
    # EnergySim alone would apply the old weather to half a substep: 0.05 K off.
    assert air == pytest.approx(expected, abs=0.005)


CHANGES = {
    "appliance_heat_fraction": 0.1,
    "power_factor": 0.9,
    "heat_pump_power": 2000.0,
    "cop": 2.0,
    "setpoint_c": 20.0,
    "comfort_band_k": 2.0,
    "initial_temperature_c": 18.0,
    "cooling_power": 2000.0,
    "cooling_cop": 2.0,
    "cooling_setpoint_c": 25.0,
    "air_capacity": 5e6,
    "wall_capacity": 3e7,
    "resistance_air_wall": 0.004,
    "resistance_wall_ambient": 0.02,
    "resistance_window": 0.05,
    "solar_aperture": 8.0,
    "solar_wall_fraction": 0.2,
    "volume": 200.0,
    "infiltration_base": 0.5,
    "infiltration_stack": 0.05,
    "infiltration_wind": 0.1,
}


def test_every_parameter_changes_the_result():
    # A cold and a hot day, so that heating and cooling both run.
    conditions = {
        "steps": 48,
        "step_s": 3600.0,
        "temp": np.repeat([-5.0, 38.0], 24),
        "ghi": np.repeat([50.0, 800.0], 24),
    }
    reference = {"cooling_power": 1000.0}
    assert CHANGES.keys() == DEFAULTS.keys()

    def outcome(config):
        results = simulate(House, context(**conditions, **config))
        return np.array([[*r.outputs.values(), *r.recorded.values()] for r in results])

    base = outcome(reference)
    for name, value in CHANGES.items():
        changed = outcome({**reference, name: value})
        assert np.abs(changed - base).max() > 0.01, name


def test_forecast_is_what_happens():
    temp = 5.0 + 5.0 * np.sin(np.arange(24 + 12 - 1))
    results = simulate(House, context(forecast_steps=12, temp=temp))
    drawn = [r.outputs["p_w"] for r in results]
    for step, result in enumerate(results):
        state = result.early["state"]
        assert state["kind"] == "forecast"
        assert len(state["forecast_w"]) == 12
        assert state["forecast_w"][: 24 - step] == drawn[step : step + 12]


def test_runs_are_bit_identical_and_instances_independent():
    ctx = context(forecast_steps=4)
    first = simulate(House, ctx)
    simulate(House, context(setpoint_c=18.0))
    assert simulate(House, ctx) == first


def test_short_time_constants_get_more_substeps():
    def substeps(step_s, **config):
        ctx = context(**config)
        weather, household = (
            {k: np.array(v) for k, v in ctx.series[name].items()}
            for name in ("weather", "household")
        )
        building = build(ctx.config, ambient_c=0.0)
        return count_substeps(
            building, exogenous(ctx.config, weather, household), step_s
        )

    assert substeps(3600.0) >= 4 * substeps(900.0)
    assert substeps(900.0, comfort_band_k=0.1) > substeps(900.0)
    results = simulate(
        House, context(step_s=3600.0, air_capacity=1e5, comfort_band_k=0.1, temp=0.0)
    )
    assert np.ptp(recorded(results, "room_temperature_c")) < 0.2


def test_overlapping_heating_and_cooling_are_refused():
    ctx = context(cooling_power=1000.0, cooling_setpoint_c=22.0)
    with pytest.raises(ValueError, match="cooling_setpoint_c"):
        House(ctx)


def test_manifest_matches_the_contract():
    allowed = {"kind", "unit", "required", "default", "min", "max", "help", "columns"}
    for name, field in MANIFEST["config"].items():
        assert field.keys() <= allowed, name
        assert field["help"], name
