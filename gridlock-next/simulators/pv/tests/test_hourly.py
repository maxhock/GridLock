"""Hourly weather in steps shorter than an hour."""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from gridlock_pv import PvSystem
from gridlock_pv.hourly import shape_hourly
from gridlock_sdk import Clock, Context, simulate
from pvlib.location import Location

AUTUMN = datetime(2023, 10, 19)
MIDNIGHT_UTC = pd.Timestamp("2023-10-18T23:00", tz="UTC")
MUNICH = Location(48.14, 11.58)
# Hourly means of a day with changing clouds, W/m2.
SUNNY_HOURS = [1.7, 59.7, 190.1, 160.8, 390.6, 210.4, 407.2, 300.9, 90.3, 150.5, 40.2]
DAY = [0.0] * 6 + SUNNY_HOURS + [0.0] * 7
CONFIG = {
    "peak_power": 1.0,
    "latitude": 48.14,
    "longitude": 11.58,
    "tilt": 45.0,
    "azimuth": 90.0,
    "losses": 0.14,
    "inverter_efficiency": 0.96,
    "timezone": "Etc/GMT-1",
}


def held(step_s, hourly=DAY):
    """Return hourly values the way the core hands them over in shorter steps."""
    return np.repeat(hourly, int(3600 / step_s))


def simulated(ghi, first_step=0, steps=None, forecast_steps=0, step_s=900.0, **config):
    """Return the results of a run that starts `first_step` steps into the day."""
    steps = steps or len(ghi) - first_step
    rows = steps + max(forecast_steps - 1, 0)
    context = Context(
        name="pv",
        config=CONFIG | config,
        clock=Clock(AUTUMN + timedelta(seconds=first_step * step_s), step_s, steps),
        forecast_steps=forecast_steps,
        series={
            "weather": {
                "ghi_w_m2": list(ghi[first_step : first_step + rows]),
                "temp_air_c": [10.0] * rows,
                "wind_speed_m_s": [1.0] * rows,
            }
        },
        outputs=frozenset({"p_w", "q_var"} | ({"state"} if forecast_steps else set())),
    )
    return simulate(PvSystem, context)


def feed_in(ghi, *args, **options):
    results = simulated(ghi, *args, **options)
    return np.array([-result.outputs["p_w"] for result in results])


def shaped(ghi, step_s, first_step=0):
    offset_s = first_step * step_s
    return shape_hourly(
        np.asarray(ghi),
        MIDNIGHT_UTC + pd.Timedelta(seconds=offset_s + step_s / 2),
        step_s,
        offset_s % 3600,
        MUNICH,
    )


@pytest.mark.parametrize(("tilt", "azimuth"), [(45, 90), (45, 180), (90, 270)])
def test_quarter_hours_follow_the_sun(tilt, azimuth):
    quarters = feed_in(held(900.0), tilt=tilt, azimuth=azimuth)
    minutes = feed_in(held(60.0), step_s=60.0, tilt=tilt, azimuth=azimuth)
    assert quarters == pytest.approx(minutes.reshape(-1, 15).mean(axis=1), abs=0.015)


def test_there_is_no_spike_at_sunrise():
    # 60 W/m2 give 0.09 W per W peak over the hour. Held constant they gave 0.40 in the
    # first quarter hour, because the sun stands at only 2 degrees there.
    sunrise = feed_in(held(900.0))[28:32]
    assert (np.diff(sunrise) > 0).all()
    assert sunrise.max() < 0.16
    assert sunrise.mean() == pytest.approx(feed_in(DAY, step_s=3600.0)[7], abs=0.005)


@pytest.mark.parametrize("step_s", [60.0, 300.0, 900.0, 1800.0])
def test_every_hour_keeps_its_light(step_s):
    ghi = shaped(held(step_s), step_s)
    assert ghi.min() >= 0
    assert ghi.reshape(24, -1).mean(axis=1) == pytest.approx(DAY)


@pytest.mark.parametrize(("start", "end"), [(29, 50), (31, 33), (28, 29), (30, 31)])
def test_an_hour_cut_by_the_run_is_the_same_as_in_a_longer_run(start, end):
    day = shaped(held(900.0), 900.0)
    part = shaped(held(900.0)[start:end], 900.0, start)
    assert part == pytest.approx(day[start:end])


def test_a_forecast_is_what_a_later_run_simulates():
    ghi = held(900.0)
    results = simulated(ghi, first_step=24, steps=12, forecast_steps=10)
    drawn = [result.outputs["p_w"] for result in results]
    for step, result in enumerate(results):
        ahead = result.early["state"]["forecast_w"]
        assert ahead[: 12 - step] == drawn[step : step + 10]
        # The forecast ends anywhere in an hour, and so may another run begin.
        later = -feed_in(ghi, first_step=24 + step, steps=10)
        assert later == pytest.approx(np.array(ahead), abs=1e-12)


@pytest.mark.parametrize("step_s", [60.0, 900.0])
def test_measured_weather_is_left_alone(step_s):
    rng = np.random.default_rng(1)
    measured = held(step_s) * rng.uniform(0.8, 1.2, int(86400 / step_s))
    # An hour that happens to be constant is still measured, and so is a cut one.
    noon = slice(int(12 * 3600 / step_s), int(13 * 3600 / step_s))
    measured[noon] = 300.0
    first = int(7.75 * 3600 / step_s)
    assert (shaped(measured, step_s) == measured).all()
    assert (shaped(measured[first:], step_s, first) == measured[first:]).all()


@pytest.mark.parametrize("step_s", [3600.0, 7200.0, 2700.0])
def test_steps_that_do_not_divide_the_hour_are_left_alone(step_s):
    ghi = np.linspace(100, 500, 8)
    assert (shaped(ghi, step_s) == ghi).all()


def test_hours_are_those_of_the_clock():
    # On a clock at UTC+5:30 the hours of the weather start at half past in UTC.
    delhi = {"latitude": 28.6, "longitude": 77.2, "timezone": "Asia/Kolkata"}
    sunrise = feed_in(held(900.0), **delhi)[28:32]
    hour = feed_in(DAY, step_s=3600.0, **delhi)[7]
    assert sunrise.mean() == pytest.approx(hour, abs=0.01)


def test_twilight_does_not_end_up_in_the_minute_of_sunrise():
    # The sun rises in the last minutes before 08:00, and DWD files count in 2.78 W/m2.
    hours = [0.0, 0.0, 2.78, 30.6]
    first = pd.Timestamp("2023-01-22T04:00", tz="UTC")
    for step_s in (60.0, 300.0, 900.0):
        values = shape_hourly(
            held(step_s, hours),
            first + pd.Timedelta(seconds=step_s / 2),
            step_s,
            0.0,
            MUNICH,
        )
        by_hour = values.reshape(4, -1)
        assert by_hour.mean(axis=1) == pytest.approx(hours)
        assert by_hour[2].max() < 10
