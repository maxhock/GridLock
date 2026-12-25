import contextlib
import io
import os
from datetime import datetime, timedelta

import ochre
import pytest
from gridlock_ochre_dwelling import Dwelling
from gridlock_ochre_dwelling.model import (
    DEFAULT_HPXML,
    DEFAULT_SCHEDULE,
    DEFAULT_WEATHER,
)
from gridlock_sdk import Clock, Context, simulate

WINTER = datetime(2023, 1, 15)
SUMMER = datetime(2023, 7, 15)
GAS_HPXML = DEFAULT_HPXML.with_name("bldg0112631-up00.xml")


def context(start=WINTER, step_s=900.0, steps=96, forecast_steps=0, name="h", **config):
    outputs = {"p_w", "q_var"} | ({"state"} if forecast_steps else set())
    return Context(
        name=name,
        config={
            "hpxml": None,
            "schedule": None,
            "weather": None,
            "initialization": 86400.0,
            "seed": 1,
            **config,
        },
        clock=Clock(start, step_s, steps),
        forecast_steps=forecast_steps,
        outputs=frozenset(outputs),
    )


def powers(results):
    return [r.outputs["p_w"] for r in results]


def mean(results, quantity):
    return sum(r.recorded[quantity] for r in results) / len(results)


@pytest.fixture(scope="module")
def winter():
    return simulate(Dwelling, context())


@pytest.mark.parametrize(("step_s", "steps"), [(60.0, 1440), (900.0, 96)])
def test_a_day_equals_ochres_own_simulation(step_s, steps):
    with contextlib.redirect_stdout(io.StringIO()):
        home = ochre.Dwelling(
            start_time=WINTER,
            time_res=timedelta(seconds=step_s),
            duration=timedelta(days=1),
            initialization_time=timedelta(days=1),
            hpxml_file=str(DEFAULT_HPXML),
            hpxml_schedule_file=str(DEFAULT_SCHEDULE),
            weather_file=str(DEFAULT_WEATHER),
            seed=1,
            save_results=False,
        )
        reference, _, _ = home.simulate()
    ours = simulate(Dwelling, context(step_s=step_s, steps=steps))

    assert len(reference) == steps
    assert powers(ours) == [kw * 1000 for kw in reference["Total Electric Power (kW)"]]
    assert [r.outputs["q_var"] for r in ours] == [
        kvar * 1000 for kvar in reference["Total Reactive Power (kVAR)"]
    ]
    assert [r.recorded["indoor_temperature_c"] for r in ours] == list(
        reference["Temperature - Indoor (C)"]
    )


def test_winter_home_draws_power_to_stay_warm(winter):
    assert all(r.outputs["p_w"] > 0 and r.outputs["q_var"] > 0 for r in winter)
    assert all(18 < r.recorded["indoor_temperature_c"] < 24 for r in winter)
    assert mean(winter, "outdoor_temperature_c") < 5
    assert mean(winter, "hvac_heating_w") > 300
    assert all(r.recorded["gas_w"] == 0 for r in winter)
    for r in winter:
        thermal = sum(
            r.recorded[f"{use}_w"]
            for use in ("hvac_heating", "hvac_cooling", "water_heating")
        )
        assert 0 < thermal <= r.outputs["p_w"]


def test_summer_home_is_cooled_instead(winter):
    summer = simulate(Dwelling, context(SUMMER))
    assert mean(summer, "outdoor_temperature_c") > 18
    assert all(r.recorded["indoor_temperature_c"] < 27 for r in summer)
    assert mean(summer, "hvac_cooling_w") > 3 * mean(winter, "hvac_cooling_w")
    assert mean(summer, "hvac_heating_w") < 0.1 * mean(winter, "hvac_heating_w")


def test_gas_house_heats_with_gas(winter):
    gas = simulate(
        Dwelling,
        context(
            hpxml=str(GAS_HPXML),
            schedule=str(DEFAULT_SCHEDULE),
            weather=str(DEFAULT_WEATHER),
        ),
    )
    electric_heat = mean(winter, "hvac_heating_w")
    assert mean(gas, "gas_w") > 2 * electric_heat
    assert mean(gas, "hvac_heating_w") < 0.5 * electric_heat
    assert sum(powers(gas)) < 0.6 * sum(powers(winter))


def test_forecast_is_what_the_home_then_draws(winter):
    foreseen = simulate(Dwelling, context(steps=80, forecast_steps=16))
    drawn = powers(winter)
    assert powers(foreseen) == drawn[:80]
    for step, result in enumerate(foreseen):
        assert result.early["state"] == {
            "kind": "forecast",
            "forecast_w": drawn[step : step + 16],
        }


def test_no_state_without_a_controller(winter):
    assert all(r.early == {} for r in winter)


def test_unseeded_homes_differ_by_name_and_repeat():
    def temperatures(name):
        # From 5 min steps on, OCHRE starts at the set point instead of near it.
        home = context(name=name, seed=None, initialization=0.0, step_s=60.0, steps=3)
        return [r.recorded["indoor_temperature_c"] for r in simulate(Dwelling, home)]

    assert temperatures("a") == temperatures("a")
    assert temperatures("a") != temperatures("b")


def test_homes_in_one_process_do_not_disturb_each_other():
    alone = powers(simulate(Dwelling, context(steps=8)))
    homes = [Dwelling(context(steps=8)), Dwelling(context(steps=8, name="b", seed=2))]
    together = []
    for step in range(8):
        for home in homes:
            home.begin_step(step, WINTER)
        together.append(homes[0].solve({})["p_w"])
    assert together == alone


def test_runs_until_the_last_step_of_the_year():
    results = simulate(Dwelling, context(datetime(2023, 12, 31)))
    assert all(p > 0 for p in powers(results))


def test_refuses_weather_that_is_not_epw():
    with pytest.raises(ValueError, match=r"h: weather /data/x\.csv is not an EPW"):
        Dwelling(context(weather="/data/x.csv"))


def test_writes_no_files_and_logs_instead_of_printing(
    tmp_path, monkeypatch, capsys, caplog
):
    monkeypatch.chdir(tmp_path)
    folder = sorted(os.listdir(DEFAULT_HPXML.parent))
    caplog.set_level("INFO")
    simulate(Dwelling, context(steps=2))
    assert list(tmp_path.iterdir()) == []
    assert sorted(os.listdir(DEFAULT_HPXML.parent)) == folder
    assert capsys.readouterr().out == ""
    assert "OCHRE: WARNING: Cooling setpoint" in caplog.text


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"step_s": 30.0}, "h: OCHRE needs a step of whole minutes.*not 30 s"),
        ({"step_s": 420.0}, "divides one hour, not 420 s"),
        ({"step_s": 7200.0}, "divides one hour, not 7200 s"),
        ({"start": datetime(2023, 1, 1, 0, 5)}, "start on a multiple of the 900 s"),
        ({"start": datetime(2024, 1, 1)}, "one year of 365 days, not 2024-01-01"),
        (
            {"start": datetime(2023, 12, 31), "forecast_steps": 2},
            "one year of 365 days, not 2023-12-31",
        ),
    ],
)
def test_refuses_times_ochre_cannot_simulate(changes, message):
    with pytest.raises(ValueError, match=message):
        Dwelling(context(**changes))
