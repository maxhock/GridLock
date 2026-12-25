from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml
from gridlock_pv import PvSystem
from gridlock_pv.chain import unit_power
from gridlock_sdk import Clock, Context, simulate
from pvlib import clearsky
from pvlib.location import Location

MANIFEST = yaml.safe_load(
    (Path(__file__).parents[1] / "simulator.yaml").read_text(encoding="utf-8")
)
MUNICH = {"latitude": 48.14, "longitude": 11.58}
DEFAULTS = {
    "peak_power": 10_000.0,
    "tilt": 30.0,
    "azimuth": 180.0,
    "losses": 0.14,
    "inverter_efficiency": 0.96,
    "timezone": "Etc/GMT-1",
    **MUNICH,
}
SUMMER = datetime(2023, 6, 21)
WINTER = datetime(2023, 12, 21)
STEP_S = 900.0


def clear_sky(start, steps, temp_air_c=20.0, wind_speed_m_s=1.0):
    """Clear-sky weather in Munich on a UTC+1 clock."""
    middles = pd.date_range(
        start + pd.Timedelta(seconds=STEP_S / 2),
        periods=steps,
        freq="15min",
        tz="Etc/GMT-1",
    )
    zenith = Location(**MUNICH).get_solarposition(middles)["apparent_zenith"]
    return {
        "ghi_w_m2": clearsky.haurwitz(zenith)["ghi"].tolist(),
        "temp_air_c": [temp_air_c] * steps,
        "wind_speed_m_s": [wind_speed_m_s] * steps,
    }


def context(
    weather,
    start=SUMMER,
    steps=96,
    forecast_steps=0,
    outputs=("p_w", "q_var"),
    step_s=STEP_S,
    **over,
):
    return Context(
        name="lv/house_4/pv",
        config=DEFAULTS | over,
        clock=Clock(start, step_s, steps),
        forecast_steps=forecast_steps,
        series={"weather": weather},
        outputs=frozenset(outputs),
    )


def day(start=SUMMER, weather=None, **over):
    weather = weather or clear_sky(start, 96)
    results = simulate(PvSystem, context(weather, start, **over))
    assert all(result.outputs["q_var"] == 0 for result in results)
    return np.array([result.outputs["p_w"] for result in results])


def test_the_config_keys_match_the_manifest():
    assert DEFAULTS.keys() | {"weather"} == MANIFEST["config"].keys()


def test_a_clear_summer_day_feeds_in_a_plausible_amount():
    p_w = day()
    assert (p_w <= 0).all()
    assert p_w.min() >= -0.96 * 10_000
    # A south roof in Munich yields 6 to 8 kWh per kWp on a cloudless day in June.
    assert 6.0 <= -p_w.sum() * 0.25 / 10_000 <= 8.0


def test_nothing_is_fed_in_at_night():
    p_w = day()
    assert (p_w[:16] == 0).all()
    assert (p_w[-10:] == 0).all()


def test_output_peaks_at_solar_noon_of_the_clock():
    # Solar noon on 21 June in Munich is 12:15 at UTC+1.
    assert day().argmin() * 0.25 == pytest.approx(12.25, abs=0.5)


def test_the_timezone_moves_the_sun():
    # The same readings on a clock that is wrong by hours must not fit the sun.
    right, wrong = day(), day(timezone="Etc/GMT-4")
    assert not np.allclose(right, wrong, rtol=0.05)


def test_daylight_saving_time_is_the_same_as_its_fixed_offset():
    summer_time = day(timezone="Europe/Berlin")
    assert summer_time == pytest.approx(day(timezone="Etc/GMT-2"))


def test_orientation_moves_production():
    east, west = day(azimuth=90.0), day(azimuth=270.0)
    assert east.argmin() < 48 < west.argmin()
    # The low winter sun favours steep modules, the high summer sun flat ones.
    assert day(WINTER, tilt=65.0).sum() < day(WINTER, tilt=10.0).sum()
    assert day(SUMMER, tilt=65.0).sum() > day(SUMMER, tilt=10.0).sum()


def test_heat_reduces_and_wind_restores_output():
    mild = day().sum()
    hot = day(weather=clear_sky(SUMMER, 96, temp_air_c=40.0)).sum()
    windy = day(
        weather=clear_sky(SUMMER, 96, temp_air_c=40.0, wind_speed_m_s=8.0)
    ).sum()
    assert mild < hot < 0
    # 20 K at -0.35 %/K.
    assert hot / mild == pytest.approx(0.92, abs=0.02)
    assert windy < hot


def test_losses_and_size():
    assert day(peak_power=5_000.0) == pytest.approx(day() / 2)
    lossless, lossy = day(losses=0.0).sum(), day(losses=0.14).sum()
    assert lossy / lossless == pytest.approx(0.86, abs=0.01)
    assert (day(losses=1.0) == 0).all()


def test_the_inverter_limits_output():
    weather = clear_sky(SUMMER, 96, temp_air_c=-20.0)
    weather["ghi_w_m2"] = [1.3 * ghi for ghi in weather["ghi_w_m2"]]
    assert day(weather=weather, losses=0.0).min() == pytest.approx(-9_600.0)


def test_forecast_starts_with_the_current_step():
    weather = clear_sky(SUMMER, 51)
    results = simulate(
        PvSystem,
        context(weather, steps=48, forecast_steps=4, outputs=("p_w", "q_var", "state")),
    )
    forecasts = [result.early["state"]["forecast_w"] for result in results]
    actual = [result.outputs["p_w"] for result in results]
    assert all(len(forecast) == 4 for forecast in forecasts)
    assert forecasts[40] == actual[40:44]
    assert forecasts[-1][0] == actual[-1]
    assert forecasts[-1][-1] < 0


def test_systems_that_differ_only_in_size_share_the_calculation():
    unit_power.cache_clear()
    weather = clear_sky(SUMMER, 96)
    for size in (1_000.0, 2_000.0, 3_000.0):
        PvSystem(context(weather, peak_power=size))
    assert unit_power.cache_info().misses == 1


@pytest.mark.parametrize(
    ("column", "bad"),
    [("ghi_w_m2", -2.0), ("ghi_w_m2", float("nan")), ("temp_air_c", float("nan"))],
)
def test_impossible_weather_is_refused(column, bad):
    weather = clear_sky(SUMMER, 96)
    weather[column][2] = bad
    with pytest.raises(ValueError, match=rf"lv/house_4/pv: {column} .* 00:30:00"):
        PvSystem(context(weather))


def test_an_unknown_timezone_is_named():
    with pytest.raises(ValueError, match="unknown timezone 'Mars/Olympus'"):
        PvSystem(context(clear_sky(SUMMER, 96), timezone="Mars/Olympus"))


def test_a_clock_change_during_the_run_is_refused():
    start = datetime(2023, 3, 26)
    with pytest.raises(ValueError, match="crosses a clock change"):
        PvSystem(context(clear_sky(start, 96), start, timezone="Europe/Berlin"))
