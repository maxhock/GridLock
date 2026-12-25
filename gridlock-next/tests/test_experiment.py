"""Every rule of the experiment file that needs no net, with its message."""

from datetime import datetime
from pathlib import Path

import pytest
import yaml
from toys import battery, ems, grid, home

from gridlock.errors import ExperimentError
from gridlock.experiment import load_experiment
from gridlock.manifests import load_manifests
from gridlock.strict_yaml import read_yaml

ROOT = Path(__file__).parents[1]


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
        ({"duration": "12 month"}, "duration: '12 month' has no fixed length"),
        ({"duration": "1 yr"}, "duration: '1 yr' has no fixed length; give days"),
        ({"duration": "2 century"}, "duration: '2 century' has no fixed length"),
        ({"data": "nowhere"}, "nowhere does not exist"),
        ({"data": "n" * 300}, "nnn does not exist"),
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
            grid(
                home(
                    home(battery(), id="annex"),
                    battery(),
                    ems("battery"),
                    placement=1,
                )
            ),
            "lv/home/annex: has nodes below it, which the controller 'ems' cannot see",
        ),
        (
            grid(home(battery(), ems("battery", strategy="save"), placement=1)),
            "lv/home/ems: config.strategy 'save': also needs fee",
        ),
        (
            grid(home(battery(), ems("battery", strategy="save"), placement=1)),
            "config.strategy 'save': give exactly one of price, flat_price; 0 are",
        ),
        (
            grid(battery(placement=1, config={"capacity": "1 Wh", "level": 0.02})),
            "lv/battery: config: needs floor <= level, but has floor 0.1, level 0.02",
        ),
        (
            grid(
                battery(
                    placement=1,
                    config={"capacity": "1 Wh", "floor": 0.8, "ceiling": 0.7},
                )
            ),
            "needs floor <= level <= ceiling, but has floor 0.8, level 0.5, "
            "ceiling 0.7",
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


def test_a_nested_home_without_children_is_seen_by_the_controller(workshop):
    root = workshop.load(
        grid(home(home(id="annex"), battery(), ems("battery"), placement=1))
    ).root
    assert root.children[0].children[0].forecast_steps == 2


def test_a_choice_that_does_not_look_ahead_needs_no_horizon(workshop):
    # A default of 2 h does not fit into steps of 50 min, and the CSV ends with the run.
    workshop.file("p.csv", "time,power_w\n0,1\n6000,2\n")
    root = workshop.load(
        grid(
            home(
                battery(),
                ems("battery", strategy="follow"),
                power=None,
                placement=1,
                config={"profile": "p.csv"},
            )
        ),
        step="50min",
        duration="200min",
    ).root
    site = root.children[0]
    assert site.children[1].config["horizon"] == 1
    assert [n.forecast_steps for n in (site, *site.children)] == [1, 1, 1]


def test_the_rules_of_a_choice_are_met(workshop):
    config = {"strategy": "save", "fee": 1, "flat_price": 2}
    workshop.load(grid(home(battery(), ems("battery", **config), placement=1)))


@pytest.mark.parametrize(
    "text", ["3500 kWh (net", "5 W/0", "5 W**", "5 {}", "5 $", "5 W 'a"]
)
def test_a_malformed_quantity_is_a_problem_like_any_other(workshop, text):
    problems = workshop.problems(grid(home(placement=1, power=text), extra=1))
    assert len(problems) == 2
    assert f"lv/home: config.power: '{text}' has an unknown unit" in problems[1]


@pytest.mark.parametrize(
    ("profile", "message"),
    [
        ({1: "a", "file": "p.csv"}, "takes file, columns and align, not ['1', 'file']"),
        (
            {"file": "p.csv", "columns": {1: "a", "x": "b"}},
            "has no column ['1', 'x']",
        ),
        ("n" * 300 + ".csv", "nnn.csv does not exist"),
    ],
)
def test_a_malformed_series_is_a_problem_like_any_other(workshop, profile, message):
    workshop.file("p.csv", "time,power_w\n0,1\n3600,2\n")
    config = {"profile": profile}
    problems = workshop.problems(grid(home(power=None, placement=1, config=config)))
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
            grid(file=None, config={"infdb": {"plz": 1, "version": 1.10}}),
            "config.infdb: version 1.1 must be in quotes, because 1.10 is read as 1.1",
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


def test_a_whole_version_number_needs_no_quotes(workshop):
    root = workshop.load(
        grid(file=None, config={"infdb": {"plz": 1, "version": 2}})
    ).root
    assert root.source.value[0].version == "2"


def test_merge_keys_work_as_in_plain_yaml(tmp_path):
    path = tmp_path / "a.yaml"
    text = """
first: &a {id: h, placement: 1}
second: {<<: *a, id: k}
deep: {er: {list: [&b {<<: *a, id: x}, {<<: [*b, *a], placement: 3}]}}
last: {<<: *b, id: m}
"""
    path.write_text(text)
    assert read_yaml(path) == yaml.safe_load(text)
    assert read_yaml(path)["last"] == {"id": "m", "placement": 1}
    for broken in ("a: {<<: *a, id: 1, id: 2}", "a: {<<: *a, <<: *a}"):
        path.write_text("x: &a {id: h}\n" + broken)
        with pytest.raises(ExperimentError, match=r"appears twice \(line 2\)"):
            read_yaml(path)


@pytest.mark.parametrize("value", ["{{energy}}", "{[1, 2]: 3}"])
def test_an_unfilled_placeholder_is_a_readable_error(tmp_path, value):
    path = tmp_path / "a.yaml"
    path.write_text(f"a: 1\nb: {value}\n")
    with pytest.raises(ExperimentError, match=r"cannot be a key \(line 2\)"):
        read_yaml(path)


def load_shipped(tmp_path, battery, hems, top="duration: 24h\nstep: 1h"):
    """Check a home that uses the real simulators' manifests."""
    path = tmp_path / "experiment.yaml"
    path.write_text(f"""
name: shipped
{top}
federation:
  id: street
  type: grid
  config: {{file: grids/lv_rural_20kv.json}}
  children:
    - id: home
      type: load
      placement: 0
      config: {{profile: households/family_2023.csv}}
      children:
        - id: battery
          type: battery
          config: {{capacity: 8 kWh, power: 4 kW, {battery}}}
        - id: hems
          type: hems
          config: {{controls: [battery], {hems}}}
""")
    return load_experiment(path, load_manifests(ROOT / "simulators"), ROOT / "data")


def test_what_the_shipped_models_refuse_is_found_before_a_run(tmp_path):
    with pytest.raises(ExperimentError) as caught:
        load_shipped(tmp_path, "initial_soc: 0.02", "max_import: 5 kW")
    assert caught.value.problems == [
        "street/home/battery: config: needs min_soc <= initial_soc <= max_soc, "
        "but has min_soc 0.1, initial_soc 0.02, max_soc 1",
        "street/home/hems: config.strategy 'mpc': also needs export_price_eur_per_kwh",
        "street/home/hems: config.strategy 'mpc': give exactly one of tariff, "
        "import_price_eur_per_kwh; 0 are given",
    ]


@pytest.mark.parametrize(
    "top", ["duration: 365 days\nstep: 15min", "duration: 50h\nstep: 50min"]
)
def test_self_consumption_runs_to_the_last_row_of_a_profile(tmp_path, top):
    root = load_shipped(tmp_path, "", "strategy: self_consumption", top).root
    assert root.children[0].forecast_steps == 1


def test_an_unused_horizon_must_still_be_a_duration(tmp_path):
    load_shipped(tmp_path, "", "strategy: self_consumption, horizon: 90min")
    with pytest.raises(ExperimentError, match="bananas"):
        load_shipped(tmp_path, "", "strategy: self_consumption, horizon: 5 bananas")


@pytest.mark.parametrize("name", ["a\0b", "n" * 300])
def test_a_folder_no_file_system_accepts_is_a_problem(workshop, name):
    folder = grid(placement="files", config={"folder": name}, id="lower")
    with pytest.raises(ExperimentError, match=r"directory .* does not exist"):
        workshop.load(grid(folder))
    with pytest.raises(ExperimentError, match="data: directory"):
        workshop.load(grid(), data=name)


def test_mpc_needs_one_step_less_than_its_horizon_beyond_the_run(tmp_path):
    prices = "import_price_eur_per_kwh: 0.3, export_price_eur_per_kwh: 0.08"
    ends = "start: 2023-12-30\nstep: 1h\nduration: "
    load_shipped(tmp_path, "", prices, ends + "25h")
    with pytest.raises(ExperimentError, match="23 step"):
        load_shipped(tmp_path, "", prices, ends + "26h")
