import math
import warnings
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
import yaml
from gridlock_profile_load import ProfileLoad
from gridlock_profile_load.standard import unit_power
from gridlock_sdk import Clock, Context, simulate

MANIFEST = yaml.safe_load(
    (Path(__file__).parents[1] / "simulator.yaml").read_text(encoding="utf-8")
)
PROFILES = MANIFEST["config"]["standard_profile"]["choices"]
HOUR_STEPS = 8760


def context(clock, forecast_steps=0, outputs=("p_w", "q_var"), series=None, **config):
    unset = {key: field.get("default") for key, field in MANIFEST["config"].items()}
    del unset["profile"]
    return Context(
        name="lv/house_4",
        config=unset | config,
        clock=clock,
        forecast_steps=forecast_steps,
        series=series or {},
        outputs=frozenset(outputs),
    )


def power(results, port="p_w"):
    return np.array([result.outputs[port] for result in results])


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize(("year", "hours"), [(2023, 8760), (2024, 8784)])
def test_a_calendar_year_uses_the_annual_energy(profile, year, hours):
    assert unit_power(profile, datetime(year, 1, 1), 3600.0, hours).sum() == (
        pytest.approx(1.0)
    )


def test_annual_energy_and_scale_reach_the_output():
    clock = Clock(datetime(2023, 1, 1), 3600.0, HOUR_STEPS)
    config = {"standard_profile": "h25", "annual_energy": 3.5e6, "scale": 2}
    results = simulate(ProfileLoad, context(clock, **config))
    assert power(results).sum() == pytest.approx(7.0e6)
    assert (power(results, "q_var") == 0).all()


@pytest.mark.parametrize("step_s", [60.0, 420.0, 1800.0, 5400.0])
def test_any_step_length_draws_the_same_energy(step_s):
    start = datetime(2023, 6, 1, 6, 10)
    steps = int(6 * 3600 / step_s)
    fine = unit_power("h25", start, 60.0, steps * int(step_s / 60))
    coarse = unit_power("h25", start, step_s, steps)
    assert coarse == pytest.approx(fine.reshape(steps, -1).mean(axis=1))


def test_a_run_across_new_year_continues_with_the_next_year():
    across = unit_power("g25", datetime(2023, 12, 31), 900.0, 192)
    assert across[:96] == pytest.approx(
        unit_power("g25", datetime(2023, 12, 31), 900.0, 96)
    )
    assert across[96:] == pytest.approx(
        unit_power("g25", datetime(2024, 1, 1), 900.0, 96)
    )


def test_a_public_holiday_looks_like_a_sunday():
    def day(number):
        return unit_power("g25", datetime(2023, 5, number), 900.0, 96)

    # Monday 1 May 2023 is Labour Day; the 7th is a Sunday, the 8th a plain Monday.
    assert day(1) == pytest.approx(day(7))
    assert day(8).sum() > 1.2 * day(1).sum()


def test_households_peak_in_the_evening():
    day = unit_power("h25", datetime(2023, 1, 11), 3600.0, 24)
    assert 17 <= day.argmax() <= 20


def test_loads_share_one_profile():
    args = ("h0", datetime(2023, 3, 1), 900.0, 96)
    assert unit_power(*args) is unit_power(*args)


def test_the_library_does_not_leave_warnings_as_errors():
    before = list(warnings.filters)
    unit_power("h0", datetime(2021, 3, 1), 900.0, 4)
    assert warnings.filters == before


def test_power_factor_sets_inductive_reactive_power():
    clock = Clock(datetime(2023, 1, 1), 900.0, 4)
    config = {"standard_profile": "g0", "annual_energy": 1e7, "power_factor": 0.9}
    results = simulate(ProfileLoad, context(clock, **config))
    p_w, q_var = power(results), power(results, "q_var")
    assert (q_var > 0).all()
    assert p_w / np.hypot(p_w, q_var) == pytest.approx(0.9)


def test_a_series_is_replayed_with_its_forecast():
    series = {
        "profile": {
            "power_w": [100.0, 200.0, 300.0, 400.0],
            "reactive_power_var": [10.0, 20.0, 30.0, 40.0],
        }
    }
    clock = Clock(datetime(2023, 1, 1), 900.0, 2)
    results = simulate(
        ProfileLoad,
        context(clock, 2, ("p_w", "q_var", "state"), series, scale=0.5),
    )
    assert power(results).tolist() == [50.0, 100.0]
    assert power(results, "q_var").tolist() == [5.0, 10.0]
    assert [result.early["state"]["forecast_w"] for result in results] == [
        [50.0, 100.0],
        [100.0, 150.0],
    ]


def test_standard_forecast_reaches_past_the_end_of_the_run():
    clock = Clock(datetime(2023, 12, 31, 23), 900.0, 4)
    config = {"standard_profile": "h25", "annual_energy": 3e6}
    results = simulate(
        ProfileLoad, context(clock, 8, ("p_w", "q_var", "state"), **config)
    )
    forecast = results[-1].early["state"]["forecast_w"]
    assert len(forecast) == 8
    assert forecast[0] == results[-1].outputs["p_w"]
    assert all(math.isfinite(value) and value > 0 for value in forecast)
