"""The PV model."""

import math
from collections.abc import Mapping
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
from gridlock_sdk import Context, Model, Value

from gridlock_pv.chain import Plant, Weather, unit_power


class PvSystem(Model):
    """A PV system that feeds in whatever the weather allows."""

    def __init__(self, context: Context) -> None:
        """Compute the power of every step of the run and its forecast."""
        super().__init__(context)
        config = context.config
        plant = Plant(
            latitude=config["latitude"],
            longitude=config["longitude"],
            tilt=config["tilt"],
            azimuth=config["azimuth"],
            losses=config["losses"],
            inverter_efficiency=config["inverter_efficiency"],
        )
        self._p_w = 0.0 - config["peak_power"] * unit_power(plant, _weather(context))
        self._step = 0

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Select the step; tell a controller the power ahead if it listens."""
        self._step = step
        if "state" not in self.context.outputs:
            return {}
        ahead = self._p_w[step : step + self.context.forecast_steps]
        return {"state": {"kind": "forecast", "forecast_w": ahead.tolist()}}

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Return the power of the current step; the inverter runs at unity cos phi."""
        return {"p_w": float(self._p_w[self._step]), "q_var": 0.0}


def _weather(context: Context) -> Weather:
    """Return the checked weather of the run with its clock turned into UTC."""
    clock = context.clock
    steps = context.series_steps
    columns = {
        name: tuple(values[:steps])
        for name, values in context.series["weather"].items()
    }
    for name, values in columns.items():
        lowest = 0.0 if name == "ghi_w_m2" else -math.inf
        for step, value in enumerate(values):
            # pvlib would turn a missing value into zero power without a word.
            if math.isnan(value) or value < lowest:
                raise ValueError(
                    f"{context.name}: {name} is {value} at {clock.time(step)}; weather "
                    "must be complete and irradiance not negative (clip the night-time "
                    "offset of a pyranometer)"
                )
    middle = clock.start + timedelta(seconds=clock.step_s / 2)
    full_hour = clock.start.replace(minute=0, second=0, microsecond=0)
    return Weather(
        first_middle=pd.Timestamp(middle - _utc_offset(context), tz="UTC"),
        into_hour_s=(clock.start - full_hour).total_seconds(),
        step_s=clock.step_s,
        temp_air_c=columns["temp_air_c"],
        ghi_w_m2=columns["ghi_w_m2"],
        wind_speed_m_s=columns["wind_speed_m_s"],
    )


def _utc_offset(context: Context) -> timedelta:
    """Return how far the run's clock is ahead of UTC."""
    name, clock = context.config["timezone"], context.clock
    try:
        zone = ZoneInfo(name)
    except (KeyError, ValueError, OSError) as error:
        raise ValueError(f"{context.name}: unknown timezone '{name}'") from error
    offsets = {
        clock.time(step).replace(tzinfo=zone).utcoffset()
        for step in range(context.series_steps)
    }
    if len(offsets) > 1:
        # The run's clock ticks evenly; a daylight-saving clock does not.
        raise ValueError(
            f"{context.name}: the run crosses a clock change of timezone '{name}'; "
            "use a zone without daylight saving, such as Etc/GMT-1"
        )
    return offsets.pop()
