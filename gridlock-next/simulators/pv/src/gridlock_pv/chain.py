"""The PVWatts chain of pvlib, from weather to AC power."""

from dataclasses import dataclass
from functools import cache

import numpy as np
import pandas as pd
from pvlib import irradiance
from pvlib.location import Location
from pvlib.modelchain import ModelChain
from pvlib.pvsystem import PVSystem
from pvlib.temperature import TEMPERATURE_MODEL_PARAMETERS

from gridlock_pv.hourly import shape_hourly

# PVWatts v5 "premium" crystalline silicon modules.
_POWER_TEMPERATURE_COEFFICIENT = -0.0035
_CELL_TEMPERATURE = TEMPERATURE_MODEL_PARAMETERS["sapm"]["open_rack_glass_polymer"]


@dataclass(frozen=True)
class Plant:
    """Everything about a PV system but its size."""

    latitude: float
    longitude: float
    tilt: float
    azimuth: float
    losses: float
    inverter_efficiency: float


@dataclass(frozen=True)
class Weather:
    """Mean weather of consecutive steps.

    `first_middle` is the middle of the first step, which starts `into_hour_s` after a
    full hour of the run's clock.
    """

    first_middle: pd.Timestamp
    into_hour_s: float
    step_s: float
    temp_air_c: tuple[float, ...]
    ghi_w_m2: tuple[float, ...]
    wind_speed_m_s: tuple[float, ...]


@cache
def unit_power(plant: Plant, weather: Weather) -> np.ndarray:
    """Return the AC power (W, >= 0) of every step for 1 W of peak power.

    The chain is linear in the system size, so neighbours that differ only in size
    share one result.
    """
    times = pd.date_range(
        weather.first_middle,
        periods=len(weather.ghi_w_m2),
        freq=pd.Timedelta(seconds=weather.step_s),
    )
    location = Location(plant.latitude, plant.longitude)
    ghi = shape_hourly(
        np.asarray(weather.ghi_w_m2),
        weather.first_middle,
        weather.step_s,
        weather.into_hour_s,
        location,
    )
    zenith = location.get_solarposition(times)["zenith"]
    parts = irradiance.erbs(ghi, zenith, times)
    chain = ModelChain.with_pvwatts(
        _system(plant),
        location,
        losses_model=lambda chain: _apply_losses(chain, plant.losses),
    )
    chain.run_model(
        pd.DataFrame(
            {
                "ghi": ghi,
                "dni": parts["dni"],
                "dhi": parts["dhi"],
                "temp_air": weather.temp_air_c,
                "wind_speed": weather.wind_speed_m_s,
            },
            index=times,
        )
    )
    power = chain.results.ac.to_numpy(dtype=float)
    power.flags.writeable = False
    return power


def _system(plant: Plant) -> PVSystem:
    return PVSystem(
        surface_tilt=plant.tilt,
        surface_azimuth=plant.azimuth,
        module_parameters={"pdc0": 1.0, "gamma_pdc": _POWER_TEMPERATURE_COEFFICIENT},
        inverter_parameters={"pdc0": 1.0, "eta_inv_nom": plant.inverter_efficiency},
        temperature_model_parameters=_CELL_TEMPERATURE,
    )


def _apply_losses(chain: ModelChain, losses: float) -> None:
    # pvlib's own loss model only takes the ten itemised PVWatts losses, not a total.
    chain.results.dc = chain.results.dc * (1 - losses)
