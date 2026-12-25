"""Write GridLock's example data: synthetic grids, weather, prices and a household.

Everything is invented here from public component libraries (pandapower standard types),
a clear-sky model (pvlib) and the BDEW household profile (demandlib). A fixed seed makes
the output reproducible, so a diff in `data/` always means a change of this script.
"""

import argparse
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import numpy as np
import pandapower as pp
import pandas as pd
from demandlib import bdew
from pvlib.location import Location
from scipy.signal import lfilter
from scipy.stats import norm

DATA = Path(__file__).resolve().parents[1] / "data"
YEAR = 2023
SEED = 2023
ZONE = "Etc/GMT-1"  # UTC+1 without daylight saving; Etc names invert the sign
MUNICH = Location(48.14, 11.58, tz=ZONE, altitude=520, name="Munich")

HOME_KW = 5.0
"""Simultaneous peak per home the LV grids are sized for, heat pump included."""
POWER_FACTOR = 0.97


@dataclass(frozen=True)
class Feeder:
    """A radial LV line with one home connected at every node along it."""

    line_type: str
    homes: int
    spacing_km: float


def add_load(net: pp.pandapowerNet, bus: int, name: str, p_mw: float) -> None:
    """Add an inductive load at the common power factor."""
    pp.create_load_from_cosphi(
        net, bus, p_mw / POWER_FACTOR, POWER_FACTOR, "underexcited", name=name
    )


def hv_grid() -> pp.pandapowerNet:
    """Return a 110 kV mesh behind two 380/110 kV transformers.

    Load `i` is the 110 kV side of substation `i + 1`, where an MV grid can be placed.
    """
    net = pp.create_empty_network(name="hv_110kv")
    ehv = pp.create_bus(net, 380.0, name="380 kV")
    main = pp.create_bus(net, 110.0, name="Main substation")
    pp.create_ext_grid(net, ehv, vm_pu=1.02, name="Transmission grid")
    for number in (1, 2):
        pp.create_transformer(
            net, ehv, main, "160 MVA 380/110 kV", name=f"380/110 kV {number}"
        )
    buses = [main]
    for number, p_mw in enumerate((32.0, 24.0, 38.0, 18.0), start=1):
        bus = pp.create_bus(net, 110.0, name=f"Substation {number}")
        add_load(net, bus, f"substation {number}", p_mw)
        buses.append(bus)
    # A ring through all substations plus one diagonal: any single line may fail.
    connections = [
        (0, 1, 14),
        (1, 2, 18),
        (2, 3, 12),
        (3, 4, 20),
        (4, 0, 16),
        (0, 3, 22),
    ]
    for a, b, km in connections:
        pp.create_line(
            net, buses[a], buses[b], km, "243-AL1/39-ST1A 110.0", name=f"{a}-{b}"
        )
    return net


def mv_grid() -> pp.pandapowerNet:
    """Return a 20 kV cable ring, run open, with one radial overhead branch.

    Loads 0 to 5 are the stations of the ring in order, 6 and 7 those of the branch.
    """
    net = pp.create_empty_network(name="mv_20kv")
    hv = pp.create_bus(net, 110.0, name="110 kV")
    busbar = pp.create_bus(net, 20.0, name="Busbar")
    pp.create_ext_grid(net, hv, name="HV grid")
    # One tap up compensates the voltage drop over the transformer and the feeders.
    pp.create_transformer(
        net, hv, busbar, "25 MVA 110/20 kV", tap_pos=-1, name="110/20 kV"
    )
    stations = []
    for index, kw in enumerate((250, 400, 180, 320, 630, 250, 160, 200)):
        bus = pp.create_bus(net, 20.0, name=f"Station {index}")
        add_load(net, bus, f"station {index}", kw / 1000)
        stations.append(bus)

    cable = "NA2XS2Y 1x150 RM/25 12/20 kV"
    ring = [busbar, *stations[:6], busbar]
    lines = [
        pp.create_line(net, a, b, km, cable, name=f"Ring {i}")
        for i, (a, b, km) in enumerate(
            zip(ring, ring[1:], (2.1, 1.2, 0.9, 1.6, 1.1, 0.8, 2.4), strict=False)
        )
    ]
    middle = lines[3]
    pp.create_switch(net, stations[2], middle, et="l", closed=False, name="Open point")
    branch = (busbar, stations[6], stations[7])
    for a, b, km in zip(branch, branch[1:], (4.5, 3.2), strict=False):
        pp.create_line(net, a, b, km, "94-AL1/15-ST1A 20.0", name="Branch")
    return net


def lv_grid(name: str, transformer: str, feeders: Sequence[Feeder]) -> pp.pandapowerNet:
    """Return a radial 0.4 kV grid behind a 20 kV transformer, one load per home."""
    net = pp.create_empty_network(name=name)
    mv = pp.create_bus(net, 20.0, name="20 kV")
    busbar = pp.create_bus(net, 0.4, name="Busbar")
    pp.create_ext_grid(net, mv, name="MV grid")
    pp.create_transformer(net, mv, busbar, transformer, name="20/0.4 kV")
    for number, feeder in enumerate(feeders, start=1):
        previous = busbar
        for _ in range(feeder.homes):
            home = len(net.load)
            node = pp.create_bus(net, 0.4, name=f"Feeder {number}, node {home}")
            pp.create_line(net, previous, node, feeder.spacing_km, feeder.line_type)
            connection = pp.create_bus(net, 0.4, name=f"Home {home}")
            pp.create_line(net, node, connection, 0.015, "NAYY 4x50 SE")
            add_load(net, connection, f"home {home}", HOME_KW / 1000)
            previous = node
    return net


def district_grid() -> pp.pandapowerNet:
    """Return a 20 kV feeder with a station per file of the folder, and a school."""
    net = pp.create_empty_network(name="district_20kv")
    previous = pp.create_bus(net, 20.0, name="Busbar")
    pp.create_ext_grid(net, previous, name="MV grid")
    for name, kw in (("north", 30), ("centre", 50), ("south", 40), ("school", 90)):
        bus = pp.create_bus(net, 20.0, name=name)
        pp.create_line(net, previous, bus, 0.8, "NA2XS2Y 1x95 RM/25 12/20 kV")
        add_load(net, bus, name, kw / 1000)
        previous = bus
    return net


_overhead = partial(Feeder, "94-AL1/15-ST1A 0.4")
_cable = partial(Feeder, "NAYY 4x150 SE")
_small = partial(lv_grid, transformer="0.25 MVA 20/0.4 kV")

GRIDS: dict[str, Callable[[], pp.pandapowerNet]] = {
    "hv_110kv": hv_grid,
    "mv_20kv": mv_grid,
    "lv_rural_20kv": partial(
        _small, "lv_rural_20kv", feeders=[_overhead(6, 0.05), _overhead(6, 0.06)]
    ),
    "lv_suburban_20kv": partial(
        lv_grid,
        "lv_suburban_20kv",
        "0.4 MVA 20/0.4 kV",
        [_cable(5, 0.03), _cable(6, 0.025), _cable(4, 0.04)],
    ),
    "district_20kv": district_grid,
    # The file name says which load of district_20kv the grid belongs to.
    "district_20kv/load_0": partial(_small, "north", feeders=[_overhead(6, 0.045)]),
    "district_20kv/load_1": partial(
        _small, "centre", feeders=[_cable(5, 0.025), _cable(5, 0.03)]
    ),
    "district_20kv/load_2": partial(
        _small, "south", feeders=[_cable(4, 0.035), _overhead(4, 0.05)]
    ),
}


def check_grid(net: pp.pandapowerNet) -> None:
    """Refuse a net that leaves the usual limits at its nominal loads."""
    net = deepcopy(net)  # the stored net carries no results
    pp.runpp(net)
    voltages = net.res_bus.vm_pu
    loading = max(
        net.res_line.loading_percent.max(), net.res_trafo.loading_percent.max()
    )
    if not voltages.between(0.95, 1.05).all() or loading > 100:
        raise ValueError(
            f"{net.name}: voltages {voltages.min():.3f} to {voltages.max():.3f} pu, "
            f"highest loading {loading:.0f} %"
        )


def drop_unused_types(net: pp.pandapowerNet) -> None:
    """Keep only the standard types in use; the full library is half of a small file."""
    for element, library in net.std_types.items():
        used = set(net[element].std_type) if element in ("line", "trafo") else set()
        net.std_types[element] = {k: v for k, v in library.items() if k in used}


def red_noise(rng: np.random.Generator, size: int, memory_steps: float) -> np.ndarray:
    """Return a unit-variance AR(1) process that forgets over `memory_steps`."""
    keep = np.exp(-1 / memory_steps)
    white = rng.standard_normal(size)
    white[1:] *= np.sqrt(1 - keep**2)
    return lfilter([1.0], [1.0, -keep], white)


def hours() -> pd.DatetimeIndex:
    """Return the start of every hour of the example year."""
    return pd.date_range(
        f"{YEAR}-01-01", f"{YEAR + 1}-01-01", freq="h", inclusive="left"
    )


def make_weather(rng: np.random.Generator) -> pd.DataFrame:
    """Return hourly mean weather: a clear sky behind clouds, seasons and fronts."""
    index = hours()
    size = len(index)
    warmth = -np.cos(2 * np.pi * (index.dayofyear - 20) / 365)  # -1 in late January

    # Weather fronts last days, single clouds hours. Winters are cloudier.
    sky = 0.8 * red_noise(rng, size, 40) + 0.6 * red_noise(rng, size, 4)
    cloud_cover = norm.cdf(sky + 0.6 - 0.35 * warmth)
    clear = MUNICH.get_clearsky(
        pd.date_range(index[0], periods=6 * size, freq="10min", tz=ZONE)
        + pd.Timedelta(minutes=5)
    )["ghi"]
    hourly_clear = clear.to_numpy().reshape(size, 6).mean(axis=1)
    # Kasten and Czeplak (1980): what a cloud cover leaves of clear-sky irradiance.
    ghi = hourly_clear * (1 - 0.75 * cloud_cover**3.4)

    daily_swing = (1.5 + 4.5 * (1 - cloud_cover)) * (1 + 0.4 * warmth)
    afternoon = np.cos(2 * np.pi * (index.hour + 0.5 - 15) / 24)
    # Smoothed, because air does not cool the moment a cloud passes.
    diurnal = pd.Series(daily_swing).rolling(24, min_periods=1).mean() * afternoon
    temperature = 9.5 + 9.5 * warmth + diurnal + 3.5 * red_noise(rng, size, 72)
    wind = np.exp(0.7 + 0.5 * red_noise(rng, size, 12))
    return pd.DataFrame(
        {
            "temp_air_c": np.asarray(temperature).round(1),
            "ghi_w_m2": ghi.round(1),
            "wind_speed_m_s": wind.round(1),
        },
        index=index,
    )


def make_prices(rng: np.random.Generator, weather: pd.DataFrame) -> pd.DataFrame:
    """Return a dynamic household tariff that follows demand, sun and wind."""
    hour = weather.index.hour.to_numpy() + 0.5
    peaks = np.exp(-(((hour - 8) / 2) ** 2)) + 1.3 * np.exp(-(((hour - 19) / 2.5) ** 2))
    weekend = weather.index.dayofweek.to_numpy() >= 5
    wholesale = (
        0.09
        + 0.05 * peaks
        - 0.02 * weekend
        - 0.10 * weather.ghi_w_m2.to_numpy() / 1000
        - 0.008 * (weather.wind_speed_m_s.to_numpy() - 2)
        + 0.015 * red_noise(rng, len(weather), 24)
    )
    grid_fees_and_levies = 0.15
    vat = 1.19
    price = vat * (wholesale + grid_fees_and_levies)
    return pd.DataFrame({"import_price": price.round(4)}, index=weather.index)


APPLIANCES = {
    # name: (power in W, minutes per use, uses per year)
    "kettle": (2000, 4, 1100),
    "hob": (1800, 30, 330),
    "oven": (2200, 45, 120),
    "small kitchen appliances": (800, 10, 700),
    "washing machine": (1900, 20, 200),
    "tumble dryer": (800, 90, 130),
    "dishwasher": (1900, 30, 250),
    "television": (120, 180, 340),
    "computers": (100, 200, 500),
    "lighting": (60, 120, 3500),
}
STANDBY_W = 100
FRIDGE_W, FRIDGE_MINUTES_ON, FRIDGE_CYCLE_MINUTES = 90, 20, 60


def make_household(rng: np.random.Generator) -> pd.DataFrame:
    """Return a family of four in 15-minute means, without heating.

    Appliances start at random, most often when the average German household uses most
    electricity. This keeps the peaks of a single home that a standard profile lacks.
    """
    index = pd.date_range(
        f"{YEAR}-01-01", f"{YEAR + 1}-01-01", freq="15min", inclusive="left"
    )
    size = 15 * len(index)
    profile = np.repeat(bdew.H25(index).to_numpy(), 15)
    popularity = profile - profile.min()  # the floor of the profile is standby use
    popularity /= popularity.sum()

    minute = np.arange(size)
    power = np.full(size, float(STANDBY_W))
    power += FRIDGE_W * (minute % FRIDGE_CYCLE_MINUTES < FRIDGE_MINUTES_ON)
    for watts, minutes, uses in APPLIANCES.values():
        for start in rng.choice(size, uses, p=popularity):
            power[start : start + minutes] += watts

    hour, workday = index.hour, index.dayofweek < 5
    asleep = (hour >= 23) | (hour < 6)
    away = workday & (hour >= 8) & (hour < 15)
    persons = np.where(away, 1, 4)
    body_heat = persons * np.where(asleep, 75, 100)
    return pd.DataFrame(
        {
            "power_w": power.reshape(-1, 15).mean(axis=1).round().astype(int),
            "internal_gains_w": body_heat,
        },
        index=index,
    )


def write_csv(table: pd.DataFrame, path: Path) -> None:
    """Write a table the way the core reads series: ISO times without an offset."""
    path.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(
        path, index_label="time", date_format="%Y-%m-%dT%H:%M", lineterminator="\n"
    )


def make_all(data: Path) -> None:
    """Write every file below `data`."""
    for name, build in GRIDS.items():
        net = build()
        check_grid(net)
        drop_unused_types(net)
        path = data / "grids" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        pp.to_json(net, str(path))

    # Independent streams: changing one table leaves the others as they are.
    weather_rng, price_rng, home_rng = np.random.default_rng(SEED).spawn(3)
    weather = make_weather(weather_rng)
    write_csv(weather, data / "weather" / f"munich_synthetic_{YEAR}.csv")
    prices = make_prices(price_rng, weather)
    write_csv(prices, data / "prices" / f"synthetic_dynamic_{YEAR}.csv")
    write_csv(make_household(home_rng), data / "households" / f"family_{YEAR}.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA, help="folder to write to")
    make_all(parser.parse_args().data)
