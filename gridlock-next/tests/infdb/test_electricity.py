import json

import pytest

from gridlock.infdb import (
    GridQuery,
    InfdbError,
    LoadInfo,
    annual_electricity,
    fetch_grids,
)


@pytest.fixture
def grid(database, tmp_path):
    return fetch_grids([GridQuery(80331, 1, 1)], tmp_path)[0]


def test_energy_per_household_and_per_floor_area(grid, loads, tmp_path):
    energy = annual_electricity(grid, loads, tmp_path)
    # kWh: 3 homes; the shop; the office; one home without its MV-supplied business.
    kwh = {0: 3 * 3000, 1: 100 * 245.7, 2: 500 * 155.7, 3: 3000}
    assert energy == pytest.approx({load: value * 1000 for load, value in kwh.items()})


def test_reused_offline(grid, loads, tmp_path, offline):
    online = annual_electricity(grid, loads, tmp_path)
    offline()
    assert annual_electricity(grid, loads, tmp_path) == online


def test_load_classes_replace_the_use(database, grid, loads, tmp_path):
    def entry(name, small, large_from=None, large=None):
        return {
            "load_class": name,
            "yearly_consumption_per_m2": small,
            "large_from_m2": large_from,
            "large_yearly_consumption_per_m2": large,
        }

    classes = [entry("retail", 38.25, 353.0, 51.0), entry("other", 30.0, 400.0, 40.0)]
    parameters = {
        "load_calculation": {
            "nonresidential_load_model": "load_class",
            "unclassified_load_class": "other",
            "load_classes": {"classes": classes},
        }
    }
    database.execute(
        "UPDATE pylovo.version SET generation_parameters = %s WHERE version_id = '10'",
        (json.dumps(parameters),),
    )
    energy = annual_electricity(grid, loads, tmp_path)
    assert energy[1] == pytest.approx(100 * 38.25e3)
    # The office has no class, takes the fallback, and is above its size limit.
    assert energy[2] == pytest.approx(500 * 40e3)
    assert energy[0] == pytest.approx(9e6)


def test_shipped_zero_for_households_is_not_an_answer(database, grid, loads, tmp_path):
    database.execute(
        "UPDATE pylovo.consumer_categories SET yearly_consumption = 0"
        " WHERE definition = 'Residential'"
    )
    with pytest.raises(InfdbError, match=r"'Residential'.*yearly_consumption is 0"):
        annual_electricity(grid, loads, tmp_path)
    energy = annual_electricity(grid, loads, tmp_path, household_wh=2e6)
    assert energy[0] == 3 * 2e6
    assert energy[1] == pytest.approx(100 * 245.7e3)


def test_loads_of_an_old_net_are_named(grid, tmp_path):
    loads = {
        4: LoadInfo(3, 0.4, "Load 12", {"max_p_mw": 0.1}),
        5: LoadInfo(3, 0.4, "Load 13", {"consumer_vertex": float("nan")}),
    }
    with pytest.raises(InfdbError, match=r"4 \('Load 12'\), 5 \('Load 13'\)"):
        annual_electricity(grid, loads, tmp_path)


def test_load_without_buildings_is_named(database, grid, loads, tmp_path):
    database.execute("DELETE FROM pylovo.buildings_result WHERE objectid = 'office'")
    with pytest.raises(InfdbError, match=r"load\(s\) 2 \(Public at vertex 15\)"):
        annual_electricity(grid, loads, tmp_path)
