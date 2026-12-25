"""Manifests are checked as strictly as experiments."""

import pytest
import yaml
from toys import SIMULATORS

from gridlock.errors import ExperimentError
from gridlock.manifests import load_manifests

GOOD = {
    "type": "x",
    "summary": "s",
    "engine": "e",
    "role": "device",
    "model": "m:M",
    "config": {},
}


NUMBER = {"kind": "number"}
WATTS = {"kind": "quantity", "unit": "W"}


def when(by_choice):
    """Return the changes that add conditions on a choice 'a' beside a number 'n'."""
    choice = {"kind": "choice", "choices": ["fast"]}
    return {"config": {"a": choice, "n": NUMBER}, "when": {"a": by_choice}}


def problems(tmp_path, **changes):
    folder = tmp_path / "x"
    folder.mkdir(exist_ok=True)
    (folder / "simulator.yaml").write_text(yaml.safe_dump(GOOD | changes))
    with pytest.raises(ExperimentError) as caught:
        load_manifests(tmp_path)
    return "\n".join(caught.value.problems)


def test_the_toys_are_found_by_type():
    found = load_manifests(SIMULATORS)
    assert found["toy-ems"].horizon_field == "horizon"
    assert found["toy-ems"].siblings_field == "controls"
    assert found["toy-home"].folder == SIMULATORS / "home"


def test_defaults_are_read_in_the_unit_of_the_field(tmp_path):
    folder = tmp_path / "x"
    folder.mkdir()
    config = {
        "a": {"kind": "quantity", "unit": "W", "default": "2 kW"},
        "b": {"kind": "quantity", "unit": "W", "default": 5},
        "c": {"kind": "duration", "default": "24h"},
    }
    text = yaml.safe_dump(GOOD | {"config": config})
    (folder / "simulator.yaml").write_text(text)
    fields = load_manifests(tmp_path)["x"].config
    assert [fields[key].default for key in "abc"] == [2000.0, 5.0, 86400.0]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"colour": 1}, "unknown key 'colour'"),
        ({"engine": None}, "'engine' must be given as text"),
        ({"role": "boss"}, "'role' must be one of grid, device, controller"),
        ({"role": "grid"}, "'prepare' is needed for grids"),
        ({"prepare": "p"}, "'prepare' is needed for grids and only for grids"),
        ({"role": "controller", "observable": True}, "'observable' is only for"),
        ({"one_of": [["a", "b"]]}, "names unknown key 'a'"),
        ({"config": {"a": {"kind": "text"}}}, "config.a: 'kind' must be one of"),
        ({"config": {"a": {"kind": "quantity"}}}, "config.a: a quantity needs a"),
        (
            {"config": {"a": {"kind": "quantity", "unit": "blub", "min": 0}}},
            "config.a: 'blub' is not defined",
        ),
        (
            {"config": {"a": {"kind": "quantity", "unit": "W", "infdb": "colour"}}},
            "InfDB has no attribute 'colour'",
        ),
        (
            {"config": {"a": {"kind": "number", "min": 1, "default": 0}}},
            "config.a: 0 is below the minimum 1",
        ),
        ({"config": {"a": {"kind": "number", "unit": "W"}}}, "unknown key(s) unit"),
        ({"config": {"a": {"kind": "choice"}}}, "a choice needs 'choices'"),
        ({"config": {"a": {"kind": "series"}}}, "a series needs 'columns'"),
        ({"config": {"a": {"kind": "horizon"}}}, "'horizon' field is only for"),
        ({"when": {"a": {"b": {}}}}, "when: a: has no choice b"),
        (when({"slow": {}}), "when: a: has no choice slow"),
        (when({"fast": {"asks": ["n"]}}), "when: a.fast: takes requires, one_of"),
        (when({"fast": {"requires": ["m"]}}), "a.fast: names unknown key(s) m"),
        (when({"fast": {"one_of": [["n", "m"]]}}), "a.fast: names unknown key(s) m"),
        (when({"fast": {"one_step": True}}), "'one_step' needs a field of kind"),
        (when(["fast"]), "when: "),
        ({"order": [["n", "m"]], "config": {"n": NUMBER}}, "'order' needs number"),
        (
            {"order": [["n", "w"]], "config": {"n": NUMBER, "w": WATTS}},
            "'order' needs number fields with the same unit and without 'infdb', "
            "not n, w",
        ),
    ],
)
def test_manifest_rules(tmp_path, changes, message):
    assert message in problems(tmp_path, **changes)


def test_two_simulators_cannot_share_a_type(tmp_path):
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "simulator.yaml").write_text(yaml.safe_dump(GOOD))
    assert "type 'x' is already in" in problems(tmp_path)


def test_an_empty_folder_is_an_error(tmp_path):
    with pytest.raises(ExperimentError, match="no simulator"):
        load_manifests(tmp_path)
