from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from gridlock.infdb import GridQuery, InfdbError, Window, fetch_demand, fetch_grids

HEAT = "ro_heat_heating_load"
FIRST = datetime.fromisoformat("2023-01-01T00:00:00+00:00")
WINDOW = Window(datetime(2023, 1, 1, 2, 30), datetime(2023, 1, 1, 5))


def add_series(database, building, level, name=HEAT, unit="W", source="ro-heat"):
    """Ten hourly values: level + hour."""
    (series_id,) = database.execute(
        "INSERT INTO ro_heat.entise_ts_metadata (name, objectid, unit, source)"
        " VALUES (%s, %s, %s, %s) RETURNING id",
        (name, building, unit, source),
    ).fetchone()
    database.cursor().executemany(
        "INSERT INTO ro_heat.entise_ts_data VALUES (%s, %s, %s)",
        [(series_id, FIRST + timedelta(hours=h), level + h) for h in range(10)],
    )
    return series_id


@pytest.fixture
def series(database):
    levels = {"shop": 1000, "home": 2000, "office": 3000, "works": 4000}
    return {b: add_series(database, b, level) for b, level in levels.items()}


@pytest.fixture
def grid(database, tmp_path):
    return fetch_grids([GridQuery(80331, 1, 1)], tmp_path)[0]


def read(demand):
    return pd.read_csv(demand.path, index_col="time")["value"]


def test_buildings_are_summed_per_load(series, grid, loads, tmp_path):
    demand = fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)
    assert {d.unit for d in demand.values()} == {"W"}
    # The value holding at 02:30 is the one of 02:00; the one of 05:00 is outside.
    residential = read(demand[0])
    assert list(residential.index) == [f"2023-01-01T0{h}:00:00" for h in (2, 3, 4)]
    expected = [0.75 * (1000 + h) + (2000 + h) for h in (2, 3, 4)]
    assert list(residential) == pytest.approx(expected)
    # Both loads at the shop's vertex together draw exactly the two buildings.
    vertex = residential + read(demand[1])
    assert list(vertex) == pytest.approx([3000 + 2 * h for h in (2, 3, 4)])
    # 100 of 4000 m2 are homes, the rest is not on this grid.
    assert list(read(demand[3])) == pytest.approx([(4000 + h) / 40 for h in (2, 3, 4)])


def test_reused_offline_for_the_same_window_only(
    series, grid, loads, tmp_path, offline
):
    online = fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)
    offline()
    assert fetch_demand(grid, loads, HEAT, WINDOW, tmp_path) == online
    longer = Window(WINDOW.start, WINDOW.end + timedelta(hours=1))
    with pytest.raises(InfdbError, match="server is down"):
        fetch_demand(grid, loads, HEAT, longer, tmp_path)


def test_a_grid_generated_again_has_its_own_series(
    series, grid, loads, tmp_path, offline
):
    fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)
    offline()
    with pytest.raises(InfdbError, match="server is down"):
        fetch_demand(replace(grid, stamp="new"), loads, HEAT, WINDOW, tmp_path)


def test_window_up_to_the_last_value(series, grid, loads, tmp_path):
    window = Window(FIRST, FIRST + timedelta(hours=10))
    values = read(fetch_demand(grid, loads, HEAT, window, tmp_path)[2])
    assert list(values) == [3000 + h for h in range(10)]


def test_window_within_one_value_keeps_its_length_known(series, grid, loads, tmp_path):
    window = Window(datetime(2023, 1, 1, 4, 10), datetime(2023, 1, 1, 4, 20))
    values = read(fetch_demand(grid, loads, HEAT, window, tmp_path)[2])
    assert list(values.index) == ["2023-01-01T04:00:00", "2023-01-01T05:00:00"]


def test_window_in_another_zone_is_converted():
    cet = timezone(timedelta(hours=1))
    window = Window(datetime(2023, 1, 1, 1, tzinfo=cet), datetime(2023, 1, 2))
    assert window.start == FIRST
    assert window.start.isoformat() == "2023-01-01T00:00:00+00:00"
    with pytest.raises(ValueError, match="empty window"):
        Window(datetime(2023, 1, 1), datetime(2023, 1, 1))


@pytest.mark.parametrize(
    ("where", "message"),
    [
        ("extract(hour FROM time AT TIME ZONE 'UTC') = 3", "gap.*04:00"),
        ("extract(hour FROM time AT TIME ZONE 'UTC') >= 4", "ends at .*04:00"),
        ("extract(hour FROM time AT TIME ZONE 'UTC') < 3", "starts at .*03:00"),
        ("true", r"has 0 value\(s\)"),
    ],
)
def test_incomplete_series_name_the_building(
    database, series, grid, loads, tmp_path, where, message
):
    database.execute(
        f"DELETE FROM ro_heat.entise_ts_data WHERE ts_metadata_id = {series['home']}"
        f" AND {where}"
    )
    with pytest.raises(InfdbError, match=f"building home .*{message}") as error:
        fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)
    assert "shop" not in str(error.value)


def test_missing_value_counts_as_gap(database, series, grid, loads, tmp_path):
    database.execute(
        "UPDATE ro_heat.entise_ts_data SET value = NULL"
        " WHERE ts_metadata_id = %s AND time = '2023-01-01T03:00Z'",
        (series["shop"],),
    )
    with pytest.raises(InfdbError, match="building shop has 1 gap"):
        fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)


def test_buildings_without_series_are_named(database, grid, loads, tmp_path):
    add_series(database, "shop", 1000)
    with pytest.raises(InfdbError, match=r"for home, office, works.*heating_load"):
        fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)


def test_series_that_do_not_add_up_are_refused(database, grid, loads, tmp_path):
    residential = {0: loads[0]}
    add_series(database, "shop", 1)
    add_series(database, "home", 1, unit="kW")
    with pytest.raises(InfdbError, match="mixes the units W, kW"):
        fetch_demand(grid, residential, HEAT, WINDOW, tmp_path)
    for building in ("shop", "home"):
        add_series(database, building, 20, name="indoor", unit="°C")
    with pytest.raises(InfdbError, match="is in '°C'; only a power"):
        fetch_demand(grid, residential, "indoor", WINDOW, tmp_path)


def test_series_of_two_sources_are_ambiguous(database, series, grid, loads, tmp_path):
    add_series(database, "home", 1, source="other-tool")
    with pytest.raises(InfdbError, match="for home, from the sources other-tool, ro-h"):
        fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)


def test_shifted_time_stamps_are_refused(database, series, grid, loads, tmp_path):
    database.execute(
        "UPDATE ro_heat.entise_ts_data SET time = time - interval '10 min'"
        " WHERE ts_metadata_id = %s",
        (series["home"],),
    )
    with pytest.raises(InfdbError, match="home, shop have different time stamps"):
        fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)


def test_absent_series_tables_point_to_ro_heat(
    database, grid, loads, tmp_path, monkeypatch
):
    monkeypatch.setenv("INFDB_TIMESERIES_SCHEMA", "elsewhere")
    with pytest.raises(InfdbError, match=r"elsewhere\.entise_ts_metadata.*ro-heat"):
        fetch_demand(grid, loads, HEAT, WINDOW, tmp_path)
