"""The committed example data: reproducible, plausible, and fitting together."""

from pathlib import Path

import numpy as np
import pandapower as pp
import pandas as pd
import pytest
from make_example_data import DATA, GRIDS, Feeder, check_grid, lv_grid, make_all

NESTED = {
    "hv_110kv": ["mv_20kv"],
    "mv_20kv": ["lv_rural_20kv", "lv_suburban_20kv"],
    "district_20kv": [n for n in GRIDS if n.startswith("district_20kv/")],
}


def read_net(name: str) -> pp.pandapowerNet:
    return pp.from_json(str(DATA / "grids" / f"{name}.json"))


def read_table(path: str) -> pd.DataFrame:
    return pd.read_csv(DATA / path, index_col="time", parse_dates=True)


def test_committed_data_is_what_the_script_writes(tmp_path: Path) -> None:
    make_all(tmp_path)
    written = {p.relative_to(tmp_path) for p in tmp_path.rglob("*.*")}
    committed = {
        p.relative_to(DATA)
        for folder in ("grids", "weather", "prices", "households")
        for p in (DATA / folder).rglob("*.*")
    }
    assert written == committed
    changed = [
        str(p)
        for p in written
        if (tmp_path / p).read_bytes() != (DATA / p).read_bytes()
    ]
    assert not changed


@pytest.mark.parametrize("name", GRIDS)
def test_grid_stays_within_limits_at_nominal_load(name: str) -> None:
    net = read_net(name)
    assert len(net.ext_grid) == 1
    assert list(net.load.index) == list(range(len(net.load)))
    check_grid(net)


@pytest.mark.parametrize("parent", NESTED)
def test_nested_slacks_match_the_loads_they_replace(parent: str) -> None:
    above = read_net(parent)
    for name in NESTED[parent]:
        net = read_net(name)
        slack_kv = net.bus.vn_kv[net.ext_grid.bus].item()
        assert set(above.bus.vn_kv[above.load.bus]) == {slack_kv}


def test_hv_grid_survives_the_loss_of_any_line() -> None:
    net = read_net("hv_110kv")
    for line in net.line.index:
        net.line.in_service = net.line.index != line
        check_grid(net)


def test_mv_ring_is_open_but_can_be_closed() -> None:
    net = read_net("mv_20kv")
    pp.runpp(net)
    opened = net.switch.element.item()
    assert net.res_line.p_from_mw[opened] == pytest.approx(0, abs=1e-3)
    net.switch.closed = True
    check_grid(net)
    pp.runpp(net)
    assert abs(net.res_line.p_from_mw[opened]) > 0.01


def test_overloaded_grid_is_refused() -> None:
    net = lv_grid("weak", "0.25 MVA 20/0.4 kV", [Feeder("NAYY 4x50 SE", 12, 0.05)])
    with pytest.raises(ValueError, match="weak: voltages"):
        check_grid(net)


def test_weather_is_munich_like() -> None:
    weather = read_table("weather/munich_synthetic_2023.csv")
    assert len(weather) == 8760 and weather.notna().all().all()
    assert 1100 < weather.ghi_w_m2.sum() / 1000 < 1300  # kWh/m2 in a year
    monthly = weather.groupby(weather.index.month).mean()
    assert monthly.ghi_w_m2[6] > 4 * monthly.ghi_w_m2[12]
    assert 8 < weather.temp_air_c.mean() < 11
    assert monthly.temp_air_c[7] - monthly.temp_air_c[1] > 14
    at_night = weather.index.hour.isin([22, 23, 0, 1, 2])
    assert (weather.ghi_w_m2[at_night] == 0).all()
    # In UTC+1 the sun over Munich culminates a quarter past twelve.
    hours = weather.index.hour + 0.5
    centre = np.average(hours, weights=weather.ghi_w_m2)
    assert centre == pytest.approx(12.25, abs=0.25)


def test_price_is_low_at_noon_and_high_in_the_evening() -> None:
    price = read_table("prices/synthetic_dynamic_2023.csv").import_price
    hourly = price.groupby(price.index.hour).mean()
    assert price.min() > 0
    assert hourly[19] - hourly[12] > 0.08


def test_household_uses_as_much_as_a_family_and_has_peaks() -> None:
    power = read_table("households/family_2023.csv").power_w
    assert len(power) == 365 * 96
    assert 2500 < power.sum() / 4000 < 4500  # kWh in a year
    assert power.max() > 3000
    hourly = power.groupby(power.index.hour).mean()
    assert hourly[19] > 2 * hourly[3]
