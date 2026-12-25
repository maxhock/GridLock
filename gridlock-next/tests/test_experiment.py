"""Every rule of the experiment file that needs no net, with its message."""

from datetime import datetime

import pytest
from toys import battery, ems, grid, home

from gridlock.errors import ExperimentError
from gridlock.strict_yaml import read_yaml


def test_a_valid_experiment_is_read_in_the_units_of_the_manifest(workshop):
    experiment = workshop.load(
        grid(
            home(
                battery(),
                ems("battery", horizon="3h"),
                placement=[1, 2],
                config={"warm_up": "15min"},
            )
        ),
        start="2023-01-15T00:00:00",
        convergence={"max_rounds": 9, "power_tolerance": "1 kW"},
    )
    assert experiment.clock.start == datetime(2023, 1, 15)
    assert (experiment.clock.step_s, experiment.clock.steps) == (3600, 4)
    assert experiment.convergence.max_rounds == 9
    assert experiment.convergence.power_tolerance_w == 1000
    assert experiment.convergence.voltage_tolerance == 1e-6
    site = experiment.root.children[0]
    assert site.path == "lv/home"
    assert site.placement == (1, 2)
    assert site.config == {
        "power": 1000.0,
        "annual_energy": None,
        "mode": "eco",
        "occupants": 2,
        "heated": True,
        "label": None,
        "warm_up": 900.0,
        "extra": None,
        "manual": None,
    }
    assert [n.forecast_steps for n in (site, *site.children)] == [3, 3, 3]
    assert experiment.root.forecast_steps == 0


def test_the_longest_horizon_of_a_site_counts(workshop):
    root = workshop.load(
        grid(
            home(
                battery("a"),
                battery("b"),
                ems("a", id="x", horizon="1h"),
                ems("b", id="y", horizon="4h"),
                placement=1,
            ),
            home(id="other", placement=2),
        )
    ).root
    assert root.children[0].forecast_steps == 4
    assert root.children[0].children[2].config["horizon"] == 1
    assert root.children[1].forecast_steps == 0


def test_all_problems_are_reported_at_once_with_their_paths(workshop):
    problems = workshop.problems(
        grid(
            home(id="a", placement=1, power="5 bananas"),
            home(id="b", power="1 kWh"),
            {"id": "c", "type": "nothing"},
        ),
        name="a b",
        colour="red",
    )
    text = "\n".join(problems)
    assert "colour: unknown key" in text
    assert "name: 'a b' must consist of" in text
    assert "lv/a: config.power: '5 bananas' has an unknown unit 'bananas'" in text
    assert "lv/b: needs a 'placement'" in text
    assert "lv/b: config.power: '1 kWh' cannot be converted to W" in text
    assert "lv/c: unknown type 'nothing'; there are: toy-battery," in text
    assert len(problems) == 6


@pytest.mark.parametrize(
    ("top", "message"),
    [
        ({"end": "2023-01-02"}, "duration: give exactly one of 'duration' and 'end'"),
        ({"duration": None}, "duration: give exactly one of 'duration' and 'end'"),
        ({"step": None}, "step: missing"),
        ({"step": "7h"}, "duration: 14400 s is not a whole multiple of the step"),
        ({"step": 0.5}, "step: must be at least 1 s"),
        ({"step": "5 m"}, "step: '5 m' cannot be converted to s"),
        ({"duration": "-1h"}, "duration: '-1h' is not a positive duration"),
        (
            {"duration": None, "end": "2022-12-31"},
            "end: 2022-12-31T00:00:00 is not after 2023-01-01T00:00:00",
        ),
        (
            {"start": "2023-01-01T00:00:00+01:00"},
            "start: '2023-01-01T00:00:00+01:00' must not have a UTC offset",
        ),
        ({"data": "nowhere"}, "nowhere does not exist"),
        ({"convergence": {"rounds": 1}}, "convergence.rounds: unknown key"),
        ({"convergence": {"power_tolerance": 1}}, "power_tolerance: '1' needs a unit"),
        ({"convergence": {"max_rounds": 1}}, "max_rounds: must be a whole number"),
        ({"processes": {"pv": 2}}, "processes.pv: no node of this type"),
        ({"processes": {"toy-grid": 0}}, "processes.toy-grid: must be a whole number"),
    ],
)
def test_top_level_rules(workshop, top, message):
    assert message in "\n".join(workshop.problems(grid(), **top))


HOME = home(placement=1)


@pytest.mark.parametrize(
    ("root", "message"),
    [
        (home(), "home: the top node must be a grid, not a device"),
        (grid(placement=1), "lv: only a child of a grid has a placement"),
        (grid(extra=1), "lv: unknown key 'extra'"),
        (grid(id="a/b"), "a/b: 'id' must consist of letters"),
        (grid("text"), "lv/children[0]: must be a node with id and type"),
        (grid(HOME, HOME), "lv: two children have the id 'home'"),
        (grid(home(placement="all")), "lv/home: placement 'all' is not a load index"),
        (grid(home(placement=-1)), "lv/home: placement '-1' is not a load index"),
        (grid(home(placement=[])), "lv/home: placement '[]' is not a load index"),
        (grid(home(placement=[1, 1])), "lv/home: placement names load [1] twice"),
        (grid(home(placement="files")), "lv/home: placement 'files' is only for grids"),
        (
            grid(home(placement="fill"), battery(placement="fill")),
            "lv: only one child can have placement 'fill'",
        ),
        (
            grid(home(battery(placement=1), placement=1)),
            "lv/home/battery: only a child of a grid has a placement",
        ),
        (
            grid(home(grid(), placement=1)),
            "lv/home/lv: a grid must be a child of a grid",
        ),
        (grid(ems("x")), "lv/ems: a controller must be a child of a site"),
        (
            grid(battery(placement=1, children=[battery()])),
            "lv/battery: type 'toy-battery' cannot have children",
        ),
        (
            grid(home(battery(id="site"), placement=1)),
            "lv/home/site: the id 'site' is reserved",
        ),
        (
            grid(home(ems("battery"), placement=1)),
            "lv/home/ems: controls 'battery', no device beside it",
        ),
        (
            grid(home(home(id="annex"), ems("annex"), placement=1)),
            "controls 'annex', but type 'toy-home' is not controllable",
        ),
        (
            grid(home(battery(), ems("battery"), ems("battery", id="b"), placement=1)),
            "lv/home/b: controls 'battery', which 'ems' controls already",
        ),
        (
            grid(home(battery(), ems("battery", horizon="90min"), placement=1)),
            "config.horizon: 5400 s is not a whole multiple of the step (3600 s)",
        ),
        (
            grid(home(battery(), ems("battery", "battery"), placement=1)),
            "['battery', 'battery'] names a node twice",
        ),
    ],
)
def test_tree_rules(workshop, root, message):
    assert message in "\n".join(workshop.problems(root))


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"colour": "red"}, "config.colour: unknown key; known: profile, power"),
        ({"power": 5}, "config.power: '5' needs a unit, for example '5 W'"),
        ({"power": "-1 W"}, "config.power: -1 W is below the minimum 0 W"),
        ({"power": "1 MW"}, "config.power: 1e+06 W is above the maximum 100000 W"),
        ({"power": None}, "config.power: is empty"),
        ({"mode": "warm"}, "config.mode: 'warm' is not one of eco, comfort"),
        ({"occupants": 1.5}, "config.occupants: '1.5' is not a whole number"),
        ({"occupants": True}, "config.occupants: 'True' is not a whole number"),
        ({"occupants": 0}, "config.occupants: 0 is below the minimum 1"),
        ({"heated": "yes"}, "config.heated: 'yes' is not true or false"),
        ({"label": 5, "occupants": 1}, "config.label: '5' is not text"),
        ({"label": "a"}, "config.label: also needs occupants"),
        ({"extra": 5}, "config.extra: must be a mapping"),
        ({"manual": "no.pdf"}, "data/no.pdf does not exist"),
        (
            {"profile": "p.csv"},
            "config: give exactly one of profile, power, annual_energy; 2 are given",
        ),
        ({"annual_energy": "infdb"}, "config.annual_energy: comes from InfDB, so its"),
        ({"annual_energy": {"infdb": {"home": 1}}}, "must be a quantity, infdb, or"),
        ({"profile": {"infdb": "heat"}}, "config.profile: comes from InfDB, so its"),
        (
            {"profile": {"infdb": "heat", "align": "start"}},
            "'infdb' takes the name of a time series and nothing else",
        ),
        (
            {"profile": {"file": "p.csv", "columns": {"watt": "x"}}},
            "config.profile: has no column ['watt']; it has ['power_w', 'gain']",
        ),
        (
            {"profile": {"file": "p.csv", "columns": {"power_w": "x"}}},
            "p.csv has no column 'x'; it has ['time', 'power_w']",
        ),
        (
            {"profile": {"file": "p.csv", "align": "end"}},
            "align must be calendar or start, not 'end'",
        ),
    ],
)
def test_config_rules(workshop, config, message):
    workshop.file("p.csv", "time,power_w\n0,1\n3600,2\n")
    problems = workshop.problems(grid(home(placement=1, config=config)))
    assert message in "\n".join(problems)


def test_a_missing_required_key_is_reported(workshop):
    problems = workshop.problems(grid(battery(placement=1, config={})))
    assert problems == ["lv/battery: config.capacity: missing"]


@pytest.mark.parametrize(
    ("root", "message"),
    [
        (grid(file=None), "exactly one of file, network, infdb; 0 are given"),
        (grid(config={"network": "pair"}), "infdb; 2 are given"),
        (grid(file="no.json"), "lv: config.file: file"),
        (grid(config={"folder": "x"}), "config.folder: only valid with placement"),
        (grid(config={"color": 1}), "config.color: unknown key; known: file, network"),
        (grid(file="p.csv"), "p.csv is neither .json nor .xlsx"),
        (
            grid(file=None, config={"infdb": {"plz": 80331, "kcid": 1}}),
            "config.infdb: InfDB query for postcode 80331",
        ),
        (
            grid(file=None, config={"infdb": [{"plz": "x"}]}),
            "config.infdb: plz 'x' is not a number",
        ),
        (
            grid(file=None, config={"infdb": {"kcid": 1}}),
            "is not a mapping with plz, kcid, bcid",
        ),
        (
            grid(grid(id="sub", placement="files"), placement=1),
            "lv/sub: placement 'files' takes no source but 'folder'",
        ),
        (
            grid(
                grid(id="sub", placement="files", file=None),
                file=None,
                config={"network": "pair"},
            ),
            "lv/sub: placement 'files' needs config.folder",
        ),
        (
            grid(
                grid(id="sub", placement="files", file=None, config={"folder": "x"}),
            ),
            "data/x does not exist",
        ),
    ],
)
def test_grid_source_rules(workshop, root, message):
    workshop.file("p.csv", "")
    assert message in "\n".join(workshop.problems(root))


def test_a_missing_experiment_is_a_readable_error(tmp_path):
    with pytest.raises(ExperimentError, match="No such file"):
        read_yaml(tmp_path / "none.yaml")


def test_yaml_is_read_without_surprises(tmp_path):
    path = tmp_path / "a.yaml"
    path.write_text("a: 1e-6\nb: 0:15\nc: 01067\nd: -3\ne: .5\nf: 2023-01-01T00:00:00")
    assert read_yaml(path) == {
        "a": 1e-6,
        "b": "0:15",
        "c": "01067",
        "d": -3,
        "e": 0.5,
        "f": datetime(2023, 1, 1),
    }
    path.write_text("a: 1\nb:\n  c: 1\n  c: 2\n")
    with pytest.raises(ExperimentError, match=r"key 'c' appears twice \(line 4\)"):
        read_yaml(path)
