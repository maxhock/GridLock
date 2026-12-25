"""Runs on a grid from InfDB, with the real simulators."""

import json
from pathlib import Path

import pandas as pd
import pytest

import gridlock.cli

ROOT = Path(__file__).parents[2]
PLZ, KCID, BCID = 91359, 1, 4
SHOPS = (2, 7)

pytestmark = pytest.mark.e2e


@pytest.fixture
def village(database):
    """Store the example village the way pylovo does: a vertex and a use per load."""
    net = json.loads((ROOT / "data/grids/lv_rural_20kv.json").read_text())
    table = net["_object"]["load"]
    loads = json.loads(table["_object"])
    count = len(loads["index"])
    use = ["Commercial" if i in SHOPS else "Residential" for i in range(count)]
    loads["columns"] += ["consumer_vertex", "category"]
    for i, row in enumerate(loads["data"]):
        row += [100.0 + i, use[i]]
    table["_object"] = json.dumps(loads)
    table["dtype"] |= {"consumer_vertex": "float64", "category": "object"}
    database.execute(
        "UPDATE pylovo.consumer_categories SET yearly_consumption = 0"  # as shipped
        " WHERE definition = 'Residential'"
    )
    database.execute(
        "INSERT INTO pylovo.grid_result (grid_result_id, version_id, plz, kcid, bcid,"
        " transformer_rated_power, grid) VALUES (100, '10', %s, %s, %s, 250, %s)",
        (PLZ, KCID, BCID, json.dumps(net)),
    )
    for i in range(count):
        shop = i in SHOPS
        database.execute(
            "INSERT INTO pylovo.buildings_result (version_id, grid_result_id, objectid,"
            " vertice_id, households, residential_floor_area,"
            " nonresidential_floor_area, nonresidential_use,"
            " residential_peak_load_in_kw, nonresidential_peak_load_in_kw)"
            " VALUES ('10', 100, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                *(f"b{i}", 100 + i, 0 if shop else 1 + i % 3),
                *((0, 80, "Commercial", 0, 6) if shop else (140, 0, None, 16.8, 0)),
            ),
        )
        # Heat demand steps up at 06:00 of the run's clock, which is 05:00 UTC.
        database.execute(
            "INSERT INTO ro_heat.entise_ts_metadata (id, name, objectid, unit, source)"
            " VALUES (%s, 'ro_heat_heating_load', %s, 'W', 'ro-heat')",
            (i, f"b{i}"),
        )
        database.execute(
            "INSERT INTO ro_heat.entise_ts_data SELECT %s, t,"
            " CASE WHEN t < '2023-01-16 05:00Z' THEN 1000 ELSE 3000 END FROM"
            " generate_series('2023-01-15Z'::timestamptz, '2023-01-18Z', '1h') t",
            (i,),
        )


@pytest.fixture
def run(village, tmp_path, monkeypatch):
    """Run an experiment file to its end; return its results as one column each."""
    monkeypatch.setattr(gridlock.cli, "CACHE", tmp_path / "cache")

    def call(experiment):
        runs = tmp_path / "runs"
        code = gridlock.cli.main(["run", str(experiment), "--runs-dir", str(runs)])
        assert code == 0
        (run_dir,) = runs.iterdir()
        table = pd.read_parquet(run_dir / "results.parquet")
        return table.pivot(
            index="time", columns=["instance", "quantity"], values="value"
        )

    return call


def test_the_example_draws_what_its_buildings_use(run):
    values = run(ROOT / "experiments/infdb.yaml")
    grid = f"grid_{PLZ}_{KCID}_{BCID}"
    power = values.xs("p_w", axis=1, level="quantity")
    homes = {i: power[f"{grid}/building_{i}"] for i in range(12)}
    # Two households on load 1 draw twice as much as one on load 0; the shop on
    # load 2 has its floor area's 80 * 245.7 kWh instead of 3500 kWh.
    assert homes[1].to_numpy() == pytest.approx(2 * homes[0].to_numpy())
    ratio = 80 * 245.7 / 3500
    assert homes[2].to_numpy() == pytest.approx(ratio * homes[0].to_numpy())
    total = sum(homes.values()) + values[grid, "losses_w"]
    assert power[grid].to_numpy() == pytest.approx(total.to_numpy(), abs=0.1)
    voltages = values[grid].filter(like="vm_pu")
    assert voltages.shape[1] == 12
    assert voltages.min().min() > 0.98


def test_demand_series_run_on_the_clock_of_the_run(run, tmp_path):
    experiment = tmp_path / "heat.yaml"
    experiment.write_text(f"""
name: heat
start: "2023-01-16T00:00"
duration: 24h
step: 1h
federation:
  id: grid
  type: grid
  config: {{infdb: {{plz: {PLZ}, version: "10"}}}}
  children:
    - id: heat
      type: load
      placement: fill
      config: {{profile: {{infdb: ro_heat_heating_load}}}}
""")
    power = run(experiment)[f"grid_{PLZ}_{KCID}_{BCID}/heat_4", "p_w"]
    assert power.tolist() == [1000] * 6 + [3000] * 18


def test_the_grids_of_a_postcode_are_listed(village, capsys):
    assert gridlock.cli.main(["infdb", str(PLZ)]) == 0
    row = capsys.readouterr().out.splitlines()[1].split()
    assert row == ["10", "2026-01-01", "1", "4", "250", "kVA", "12"]
    assert gridlock.cli.main(["infdb", "10115"]) == 1
    assert "no grids for postcode 10115" in capsys.readouterr().err
