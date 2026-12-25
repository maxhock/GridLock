"""Placement, cloning, nets and wiring."""

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from toys import battery, ems, grid, home, net

import gridlock.infdb
from gridlock.infdb import DemandSeries, InfdbError
from gridlock.prepare import Plan


def names(plan: Plan):
    return [i.name for root in plan.roots for i in root.walk()]


def specs_of(plan):
    folder = plan.experiment.path.parent / "run" / "spec"
    return {path.stem: json.loads(path.read_text()) for path in folder.iterdir()}


def spec_of(plan, instance):
    """Return an instance as its process will read it, and the process."""
    for process in specs_of(plan).values():
        for entry in process["instances"]:
            if entry["name"] == instance:
                return entry, process
    raise KeyError(instance)


def test_a_node_becomes_one_instance_per_load_with_its_subtree(workshop):
    plan = workshop.plan(
        grid(home(battery(), placement="fill"), battery(id="big", placement=2))
    )
    assert names(plan) == [
        *("lv", "lv/home_1", "lv/home_1/battery", "lv/home_3", "lv/home_3/battery"),
        "lv/big_2",
    ]
    assert plan.roots[0].unclaimed_loads() == []


def test_unclaimed_loads_are_reported(workshop):
    plan = workshop.plan(grid(home(placement=2)))
    assert plan.roots[0].unclaimed_loads() == [1, 3]


@pytest.mark.parametrize(
    ("root", "message"),
    [
        (
            grid(home(placement=[1, 2]), battery(placement=2)),
            "lv/battery: load 2 is already taken by 'home'",
        ),
        (grid(home(placement=[1, 7, 8, 9])), "lv.json has no load 7-9"),
        (
            grid(home(placement=[1, 2, 3]), battery(placement="fill")),
            "lv/battery: no load of",
        ),
        (
            grid(grid(id="sub", placement=1, file="two.json")),
            "must have exactly one slack (ext_grid) to hang on load 1, it has 2",
        ),
        (
            grid(grid(id="sub", placement=1, file="mv.json")),
            "mv.json is at 20 kV, but load 1 of lv is at 0.4 kV",
        ),
        (grid(file="none.json"), "none.json has no slack"),
        (
            grid(file=None, config={"network": "nope"}),
            "simulator 'toy-grid' could not prepare the nets:\n"
            "INFO preparing toy-grid-0-nope\nno network called nope",
        ),
    ],
)
def test_rules_that_need_the_net(workshop, root, message):
    workshop.file("two.json", net([1], slacks=[0.4, 0.4]))
    workshop.file("none.json", net([1], slacks=[]))
    workshop.file("mv.json", net([1], slacks=[20]))
    problems = workshop.problems(root, stage="plan")
    assert len(problems) == 1
    assert message in problems[0]


def test_warnings_of_prepare_name_the_net(workshop, caplog):
    path = workshop.file("own.json", net([1], slacks=[0.4]) | {"own_power": True})
    workshop.plan(grid(grid(id="sub", placement=1, file="own.json")))
    assert [r.message for r in caplog.records if r.levelname == "WARNING"] == [
        f"{path}: own power removed"
    ]


def three_levels(workshop):
    workshop.file("hv.json", net({4: 20, 5: 20}, slacks=[110]))
    workshop.file("mv.json", net({7: 0.4, 8: 0.4}, slacks=[20]))
    return grid(
        grid(
            grid(
                home(battery(), ems("battery"), placement=1),
                placement="fill",
            ),
            id="mv",
            file="mv.json",
            placement=[4, 5],
        ),
        id="hv",
        file="hv.json",
    )


def test_wiring_of_three_grid_levels(workshop):
    plan = workshop.plan(three_levels(workshop))
    assert len(names(plan)) == 1 + 2 + 4 + 4 * 3

    root, process = spec_of(plan, "hv")
    assert process["process"] == "toy-grid-0"
    assert set(process["peers"]) == specs_of(plan).keys() - {"toy-grid-0"}
    assert root["inputs"] == {
        f"load_{i}/{quantity}": {
            "type": "double",
            "wait": True,
            "sources": [f"hv/mv_{i}/{quantity}"],
        }
        for i in (4, 5)
        for quantity in ("p_w", "q_var")
    }
    assert root["outputs"]["load_4/vm_pu"] == {
        "type": "double",
        "key": "hv/load_4/vm_pu",
        "tolerance": 1e-6,
    }
    assert root["outputs"]["p_w"]["tolerance"] == 0.1

    middle, process = spec_of(plan, "hv/mv_5")
    assert process["process"] == "toy-grid-1"
    assert middle["inputs"]["slack/vm_pu"] == {
        "type": "double",
        "wait": False,
        "sources": ["hv/load_5/vm_pu"],
    }

    lowest, process = spec_of(plan, "hv/mv_5/lv_8")
    assert process["process"] == "toy-grid-2"
    assert len(process["instances"]) == 4
    assert lowest["inputs"]["slack/vm_pu"]["sources"] == ["hv/mv_5/load_8/vm_pu"]
    # The site and its battery sit on the same load.
    assert lowest["inputs"]["load_1/p_w"]["sources"] == [
        "hv/mv_5/lv_8/home_1/p_w",
        "hv/mv_5/lv_8/home_1/battery/p_w",
    ]
    assert lowest["outputs"].keys() == {"p_w", "q_var", "load_1/vm_pu"}


def test_wiring_of_a_site_with_a_controller(workshop):
    workshop.file("price.csv", "time,price\n0,0.3\n86400,0.3\n")
    plan = workshop.plan(
        grid(
            home(
                battery("a"),
                battery("b"),
                ems("a", horizon="3h", price="price.csv"),
                placement=1,
            )
        )
    )
    controller, _ = spec_of(plan, "lv/home_1/ems")
    assert controller["inputs"] == {
        f"{id_}/state": {"type": "json", "wait": True, "sources": [f"{key}/state"]}
        for id_, key in {
            "site": "lv/home_1",
            "a": "lv/home_1/a",
            "b": "lv/home_1/b",
        }.items()
    }
    assert controller["outputs"] == {
        "a/setpoint_w": {
            "type": "double",
            "key": "lv/home_1/ems/a/setpoint_w",
            "tolerance": 0.1,
        }
    }
    assert controller["config"]["horizon"] == controller["forecast_steps"] == 3
    price = (
        (workshop.folder / "run" / controller["series"]["price"]).read_text().split()
    )
    assert len(price) == 1 + 4 + 2
    controlled, _ = spec_of(plan, "lv/home_1/a")
    assert controlled["inputs"]["setpoint_w"]["wait"] is True
    free, _ = spec_of(plan, "lv/home_1/b")
    assert free["inputs"] == {}
    assert free["outputs"]["state"] == {"type": "json", "key": "lv/home_1/b/state"}
    site, _ = spec_of(plan, "lv/home_1")
    assert site["inputs"]["vm_pu"]["sources"] == ["lv/load_1/vm_pu"]


def test_without_a_controller_nobody_publishes_a_state(workshop):
    plan = workshop.plan(grid(home(battery(), placement=1)))
    assert spec_of(plan, "lv/home_1")[0]["outputs"].keys() == {"p_w", "q_var"}
    assert spec_of(plan, "lv/home_1/battery")[0]["inputs"] == {}


def test_every_input_is_published_by_another_process(workshop):
    plan = workshop.plan(three_levels(workshop), processes={"toy-home": 3})
    publisher = {}
    specs = list(specs_of(plan).values())
    for process in specs:
        for instance in process["instances"]:
            for output in instance["outputs"].values():
                assert output["key"] not in publisher
                publisher[output["key"]] = process["process"]
    for process in specs:
        for instance in process["instances"]:
            for port in instance["inputs"].values():
                for source in port["sources"]:
                    assert publisher[source] != process["process"]
    sizes = {p.name: len(p.instances) for p in plan.processes}
    assert [sizes[f"toy-home-{i}"] for i in range(3)] == [1, 1, 2]


def test_clones_share_one_prepared_net(workshop):
    plan = workshop.plan(three_levels(workshop))
    request = json.loads(
        (workshop.folder / "run/nets/toy-grid.request.json").read_text()
    )
    assert len(request["nets"]) == 3
    grids = {spec_of(plan, f"hv/mv_{i}/lv_7")[0]["files"]["net"] for i in (4, 5)}
    assert len(grids) == 1


class TestFiles:
    def root(self, **config):
        below = grid(
            grid(home(placement="fill"), id="lv", file=None, placement="files"),
            *(),
            id="mv",
            file=None,
            placement="files",
            config=config,
        )
        return grid(below, id="hv", file="hv.json")

    def fill(self, workshop, folder):
        workshop.file("hv.json", net({4: 20, 5: 20}, slacks=[110]))
        for i in (4, 5):
            workshop.file(f"{folder}/load_{i}.json", net([i], slacks=[20]))
            workshop.file(f"{folder}/load_{i}/load_{i}.json", net([0, 1]))

    def test_each_file_becomes_a_grid_on_its_load(self, workshop):
        self.fill(workshop, "hv")
        assert names(workshop.plan(self.root())) == [
            "hv",
            *("hv/mv_4", "hv/mv_4/lv_4"),
            *("hv/mv_4/lv_4/home_0", "hv/mv_4/lv_4/home_1"),
            *("hv/mv_5", "hv/mv_5/lv_5"),
            *("hv/mv_5/lv_5/home_0", "hv/mv_5/lv_5/home_1"),
        ]

    def test_the_folder_can_be_named(self, workshop):
        self.fill(workshop, "elsewhere")
        assert len(names(workshop.plan(self.root(folder="elsewhere")))) == 9

    def test_foreign_files_and_missing_folders_are_errors(self, workshop):
        self.fill(workshop, "hv")
        for name in ("load_4.xlsx", "load_05.json", "notes.txt", "load_9/load_1.json"):
            workshop.file(f"hv/{name}", "")
        (problem,) = workshop.problems(self.root(), stage="plan")
        assert problem.startswith("hv/mv: ")
        for name in ("load_4.xlsx", "load_05.json", "notes.txt", "load_9/ (no net"):
            assert name in problem

    def test_a_missing_folder_is_an_error(self, workshop):
        workshop.file("hv.json", net({4: 20}, slacks=[110]))
        (problem,) = workshop.problems(self.root(), stage="plan")
        assert "data/hv with one net per load does not exist" in problem

    def test_a_file_for_an_unknown_load_is_an_error(self, workshop):
        self.fill(workshop, "hv")
        workshop.file("hv/load_6.json", net([1], slacks=[20]))
        workshop.file("hv/load_6/load_1.json", net([1]))
        (problem,) = workshop.problems(self.root(), stage="plan")
        assert "hv.json has no load 6" in problem


@dataclass(frozen=True)
class FakeGrid:
    name: str
    path: Path


@pytest.fixture
def fake_infdb(workshop, monkeypatch):
    """Stand in for the database: grids named in `found`, 1000 kWh times load index."""
    calls = []

    class Fake:
        found = ("80331_1_1", "80331_1_2")

    def fetch_grids(queries, cache):
        calls.append(queries)
        return [
            FakeGrid(n, workshop.file(f"db/{n}.json", net([1, 2]))) for n in Fake.found
        ]

    def annual_electricity(grid, loads, cache, household_wh):
        calls.append((grid.name, sorted(loads)))
        assert all(load.attributes == {"vertex": str(i)} for i, load in loads.items())
        return {i: i * (household_wh or 1e6) for i in loads}

    def fetch_demand(grid, loads, name, window, cache):
        if name != "heat":
            raise InfdbError(f"no series {name}")
        calls.append((name, sorted(loads), window.start.hour, window.end.hour))
        path = workshop.file(
            "db/heat.csv",
            "time,value\n2022-12-31T23:00,1\n2023-01-01T01:00,2\n2023-01-02,3\n",
        )
        return {i: DemandSeries(path, "kW") for i in loads}

    for function in (fetch_grids, annual_electricity, fetch_demand):
        monkeypatch.setattr(gridlock.infdb, function.__name__, function)
    Fake.calls = calls
    return Fake


INFDB = {"infdb": {"plz": 80331}}


def test_a_postcode_becomes_one_root_per_grid(workshop, fake_infdb):
    plan = workshop.plan(
        grid(
            home(
                battery(),
                power=None,
                placement="fill",
                config={"annual_energy": "infdb"},
            ),
            file=None,
            config=INFDB,
        )
    )
    assert [root.name for root in plan.roots] == ["lv_80331_1_1", "lv_80331_1_2"]
    assert len(names(plan)) == 2 * (1 + 2 * 2)
    energy = spec_of(plan, "lv_80331_1_2/home_2")[0]["config"]["annual_energy"]
    assert energy == pytest.approx(2000)
    assert ("80331_1_1", [1, 2]) in fake_infdb.calls


def test_the_energy_of_a_household_can_be_given(workshop, fake_infdb):
    config = {"annual_energy": {"infdb": {"household": "3 MWh"}}}
    node = home(power=None, placement=2, config=config)
    plan = workshop.plan(grid(node, file=None, config=INFDB))
    energy = spec_of(plan, "lv_80331_1_1/home_2")[0]["config"]["annual_energy"]
    assert energy == pytest.approx(6000)


def test_demand_series_are_converted_and_cover_the_forecast(workshop, fake_infdb):
    plan = workshop.plan(
        grid(
            home(
                battery(),
                ems("battery", horizon="2h"),
                power=None,
                placement=1,
                config={"profile": {"infdb": "heat"}},
            ),
            file=None,
            config=INFDB,
        )
    )
    path = spec_of(plan, "lv_80331_1_1/home_1")[0]["series"]["profile"]
    assert (workshop.folder / "run" / path).read_text().split() == [
        # InfDB's times are UTC, the run's an hour ahead.
        *("power_w,gain", *["1000.0,1.0"] * 2, *["2000.0,1.0"] * 3)
    ]
    assert ("heat", [1], 23, 4) in fake_infdb.calls


def test_infdb_errors_name_the_grid(workshop, fake_infdb):
    config = {"profile": {"infdb": "cold"}}
    node = home(power=None, placement=1, config=config)
    root = grid(node, file=None, config=INFDB)
    assert "lv_80331_1_1: no series cold" in workshop.problems(root, stage="plan")


def test_nested_infdb_grids_need_one_per_load(workshop, fake_infdb):
    def root(placement):
        return grid(grid(id="sub", file=None, config=INFDB, placement=placement))

    plan = workshop.plan(root([3, 1]))
    nets = {i.name: i.source.infdb.name for i in plan.roots[0].children}
    assert nets == {"lv/sub_3": "80331_1_1", "lv/sub_1": "80331_1_2"}
    (problem,) = workshop.problems(root("fill"), stage="plan")
    assert "lv/sub: config.infdb: selects 2 grids for 3 loads" in problem


def test_a_grid_selected_twice_is_an_error(workshop, fake_infdb):
    fake_infdb.found = ("80331_1_1", "80331_1_1")
    root = grid(file=None, config=INFDB)
    (problem,) = workshop.problems(root, stage="plan")
    assert "select lv_80331_1_1 twice" in problem


def test_the_core_needs_no_simulator_library():
    code = (
        "import sys, gridlock.cli; print([m for m in sys.modules if 'pandapower' in m])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.stdout.strip() == "[]", result.stderr
