"""The course of the irradiance within the hour, for weather that is an hourly mean."""

import numpy as np
import pandas as pd
from pvlib.location import Location

_HOUR_S = 3600.0


def shape_hourly(
    ghi: np.ndarray,
    first_middle: pd.Timestamp,
    step_s: float,
    into_hour_s: float,
    location: Location,
) -> np.ndarray:
    """Give irradiance that is constant within every clock hour the sun's course.

    An hourly mean held over shorter steps puts far too much light into the steps with
    the lowest sun, where the split into direct and diffuse light then finds an absurdly
    strong beam. Within each hour the values here follow the clear sky and keep the
    hour's mean. Light beyond what a clear sky gives, such as twilight in the hour of
    sunrise, stays constant: following a sun that is up for the last minutes only, all
    of it would fall into these. `into_hour_s` is how long the first step starts after a
    full hour.

    A single change within an hour shows that the weather is finer than hourly. It is
    then left alone everywhere, also in hours that happen to be constant or that the
    run cuts so short that only one value of them is known.
    """
    per_hour = _HOUR_S / step_s
    if per_hour < 2 or per_hour % 1 or into_hour_s % step_s:
        return ghi  # the steps do not divide the clock hours
    per_hour, first = int(per_hour), int(into_hour_s / step_s)
    hours = (first + np.arange(len(ghi))) // per_hour
    if (np.diff(ghi)[np.diff(hours) == 0] != 0).any():
        return ghi
    # The first and last hour count in full, or their mean would be that of the part
    # inside the run and the same instant would differ between two runs.
    middles = pd.date_range(
        first_middle - pd.Timedelta(seconds=first * step_s),
        periods=(hours[-1] + 1) * per_hour,
        freq=pd.Timedelta(seconds=step_s),
    )
    clear = location.get_clearsky(middles, model="haurwitz")["ghi"].to_numpy()
    by_hour = clear.reshape(-1, per_hour)
    mean = by_hour.mean(axis=1, keepdims=True)
    course = np.divide(by_hour, mean, out=np.zeros_like(by_hour), where=mean > 0)
    inside = slice(first, first + len(ghi))
    explained = np.minimum(ghi, np.repeat(mean, per_hour)[inside])
    return explained * course.ravel()[inside] + (ghi - explained)
