"""BDEW standard load profiles from demandlib on the time axis of a run.

The profiles are defined in legal time, the run's clock is UTC+1 all year.
"""

import warnings
from datetime import datetime, timedelta
from functools import cache

import holidays
import numpy as np
import pandas as pd
from demandlib import bdew

_QUARTER_S = 900.0
_CLOCK = "Etc/GMT-1"  # UTC+1; Etc names invert the sign
_LEGAL_TIME = "Europe/Berlin"
_REVISION_2025 = {
    "g25": bdew.G25,
    "h25": bdew.H25,
    "l25": bdew.L25,
    "p25": bdew.P25,
    "s25": bdew.S25,
}


@cache
def unit_power(profile: str, start: datetime, step_s: float, steps: int) -> np.ndarray:
    """Return the mean power (W) of every step for an annual energy of 1 Wh.

    Hundreds of loads differ only in their annual energy, so the result is shared.
    """
    end = start + timedelta(seconds=steps * step_s)
    # An end at midnight on 1 January belongs to the year before.
    last_year = (end - timedelta(microseconds=1)).year
    quarters = np.concatenate(
        [_unit_year(profile, year) for year in range(start.year, last_year + 1)]
    )
    # Interpolating the energy drawn so far gives the exact mean over a step of any
    # length and alignment, because the power is constant within a quarter hour.
    energy_wh = np.concatenate([[0.0], np.cumsum(quarters) * _QUARTER_S / 3600])
    offset_s = (start - datetime(start.year, 1, 1)).total_seconds()
    edges_s = offset_s + np.arange(steps + 1) * step_s
    at_edges = np.interp(edges_s, np.arange(len(energy_wh)) * _QUARTER_S, energy_wh)
    power = np.diff(at_edges) * 3600 / step_s
    power.flags.writeable = False
    return power


@cache
def _unit_year(profile: str, year: int) -> np.ndarray:
    """Return the power (W) per quarter hour of a year on the clock that uses 1 Wh."""
    public_holidays = list(holidays.country_holidays("DE", years=year))
    # ElecSlp sets a process-wide filter that turns every later warning into an error.
    with warnings.catch_warnings():
        if profile in _REVISION_2025:
            index = pd.date_range(
                datetime(year, 1, 1),
                datetime(year + 1, 1, 1),
                freq="15min",
                inclusive="left",
            )
            values = _REVISION_2025[profile](index, holidays=public_holidays)
        else:
            profiles = bdew.ElecSlp(year, holidays=public_holidays).get_profiles()
            values = profiles[profile]
    power = values.to_numpy(dtype=float)[_legal_quarters(year)]
    # The published profiles miss their nominal annual energy by up to a percent,
    # depending on the year's weekdays, and legal time skips an hour in spring that it
    # repeats in autumn; the experiment states the energy to meet.
    return power / (power.sum() * _QUARTER_S / 3600)


def _legal_quarters(year: int) -> np.ndarray:
    """Return which quarter hour of the legal year each one on the clock is."""
    start = pd.Timestamp(year, 1, 1)
    clock = pd.date_range(
        start, pd.Timestamp(year + 1, 1, 1), freq="15min", inclusive="left", tz=_CLOCK
    )
    legal = clock.tz_convert(_LEGAL_TIME).tz_localize(None)
    return ((legal - start) // pd.Timedelta(seconds=_QUARTER_S)).to_numpy()
