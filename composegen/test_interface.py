"""Interface declarations: what they refuse, and what composegen writes from them."""

from typing import Any

import pytest
from treelib import Tree

import interface
import load
import monkeypatch

SENDER: dict[str, Any] = {
    "class": "battery",
    "inputs": [{"name": "request", "unit": "W"}],
    "outputs": [
        {"name": "power", "unit": "W", "tolerance": 0.1},
        {"name": "soc", "unit": "", "tolerance": 1e-6},
        {"name": "state", "type": "string", "record": True},
    ],
}
RECEIVER: dict[str, Any] = {
    "class": "hems",
    "inputs": [
        {"name": "power", "unit": "kW"},
        {"name": "soc", "unit": ""},
    ],
    "outputs": [{"name": "request", "unit": "W", "tolerance": 0.1}],
}


def _pair() -> tuple[interface.Interface, interface.Interface]:
    return interface.parse(SENDER), interface.parse(RECEIVER)


def _with(document: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {**document, **changes}


def test_a_declared_pair_fits_in_both_directions() -> None:
    battery, hems = _pair()

    assert interface.check_neighbours(battery, [hems]) == []
    assert interface.check_neighbours(hems, [battery]) == []


def test_a_value_the_other_side_does_not_read_is_refused() -> None:
    battery = interface.parse(SENDER)
    hems = interface.parse(_with(RECEIVER, inputs=RECEIVER["inputs"][:1]))

    assert any("nobody reads" in p for p in interface.check_neighbours(battery, [hems]))


def test_a_value_read_but_never_published_is_refused() -> None:
    battery = interface.parse(_with(SENDER, outputs=SENDER["outputs"][1:]))
    hems = interface.parse(RECEIVER)

    problems = interface.check_neighbours(battery, [hems])
    assert any("does not publish" in p for p in problems)


def test_units_of_one_quantity_convert_and_others_do_not() -> None:
    battery = interface.parse(SENDER)
    wrong = [{"name": "power", "unit": "degC"}]
    hems = interface.parse(_with(RECEIVER, inputs=wrong + RECEIVER["inputs"][1:]))

    assert "cannot convert" in interface.check_neighbours(battery, [hems])[0]


@pytest.mark.parametrize(
    "bad, message",
    [
        (
            {"outputs": [{"name": "x", "unit": "lb", "tolerance": 1}]},
            "unknown unit",
        ),
        (
            {"outputs": [{"name": "x", "type": "string", "tolerance": 1}]},
            "only a double",
        ),
        (
            {"outputs": [{"name": "x", "unit": "W", "colour": "red"}]},
            "unknown",
        ),
        (
            {
                "inputs": [
                    {"name": "x"},
                    {"name": "x"},
                ],
            },
            "twice",
        ),
        ({"outputs": [{"unit": "W"}]}, "needs a 'name'"),
        (
            {"iterates": True, "outputs": [{"name": "x", "unit": "W"}]},
            "needs a tolerance",
        ),
        ({"iterates": "yes"}, "true or false"),
        ({"outputs": [{"name": "x", "type": "int"}]}, "type must be"),
    ],
)
def test_a_malformed_declaration_is_refused(bad: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        interface.parse({"class": "a", **bad})


@pytest.fixture
def float_tolerance():
    """CST's schema as shipped, restored after the test that patches it."""
    from cosim_toolbox.sims.helicsConfig import HelicsMsg

    dicts = (
        HelicsMsg._var_attr,
        HelicsMsg._pub_var,
        HelicsMsg._sub_var,
        HelicsMsg._inp_var,
    )
    saved = [d["tolerance"] for d in dicts]
    yield monkeypatch._allow_float_tolerance
    for d, value in zip(dicts, saved):
        d["tolerance"] = value


def _federation():
    from cosim_toolbox.sims import FederateConfig, FederationConfig

    federation = FederationConfig("S", "A", "F", use_meta_db="json", use_data_db="csv")
    for name in ("battery", "hems"):
        federation.add_federate_config(FederateConfig(name, period=1))
    return federation


def _helics(federation, name: str, kind: str) -> dict[str, dict]:
    federation.define_io()
    entries = federation.federates[name].helics.write_json().get(kind, [])
    return {e["key"].rsplit("/", 1)[-1]: e for e in entries}


def test_cst_refuses_a_float_tolerance_until_it_is_patched(float_tolerance) -> None:
    battery, hems = _pair()

    with pytest.raises(ValueError, match="float"):
        load._wire_interface_pair(_federation(), battery, "battery", hems, "hems")

    float_tolerance()
    load._wire_interface_pair(_federation(), battery, "battery", hems, "hems")


def test_helics_gets_the_unit_and_the_tolerance_from_the_interfaces(
    float_tolerance,
) -> None:
    float_tolerance()
    federation = _federation()
    battery, hems = _pair()

    load._wire_interface_pair(federation, battery, "battery", hems, "hems")
    load._add_interface_records(federation, battery, "battery")

    published = _helics(federation, "battery", "publications")
    read = _helics(federation, "hems", "subscriptions")
    assert published["power"]["unit"] == "W"
    assert published["power"]["tolerance"] == 0.1
    assert published["power"]["only_transmit_on_change"] is True
    assert published["soc"]["tolerance"] == 1e-6
    assert "tolerance" not in published["state"]  # a record is not in the loop
    assert read["power"]["unit"] == "kW"  # HELICS converts W to kW
    assert "tolerance" not in read["power"]  # the publisher's 0.1 would be 0.1 kW here
    assert _helics(federation, "hems", "publications")["request"]["tolerance"] == 0.1


def test_a_pair_that_does_not_fit_raises_before_anything_is_registered() -> None:
    battery = interface.parse(_with(SENDER, outputs=[]))
    hems = interface.parse(RECEIVER)
    federation = _federation()

    with pytest.raises(ValueError, match="do not fit"):
        load._wire_interface_pair(federation, battery, "battery", hems, "hems")

    assert federation.federates["battery"].outputs == {}


def test_example_interfaces_parse_and_fit() -> None:
    template = interface.load(load._FEDERATES_DIR / "template/interface.yaml")
    examples = load._FEDERATES_DIR.parent / "docs/interface-examples"
    if not examples.is_dir():  # the composegen image has no docs/
        pytest.skip("docs/interface-examples is not in this image")
    battery = interface.load(examples / "battery.yaml")
    hems = interface.load(examples / "building-hems.yaml")
    house = interface.load(examples / "ochre-house.yaml")
    assert template.cls == "template"
    assert interface.check_neighbours(hems, [battery, house]) == []


def test_a_federate_with_two_neighbours_is_checked_against_both() -> None:
    battery, hems = _pair()
    other = interface.parse(
        {"class": "b2", "outputs": [{"name": "power", "unit": "W", "tolerance": 1}]}
    )

    problems = interface.check_neighbours(hems, [battery, other])

    assert any("reads 'power' from" in p for p in problems)


def test_a_link_without_a_tolerance_sends_every_change() -> None:
    out = interface.parse(
        {"class": "a", "outputs": [{"name": "x", "unit": "W"}]}
    ).outputs[0]

    assert out.tolerance is None


def test_idx_names_expand_once_per_load_index_and_upstream_splits_a_grid() -> None:
    grid = interface.parse(
        {
            "class": "grid",
            "inputs": [
                {"name": "load_{idx}/p", "unit": "W"},
                {
                    "name": "load_{idx}/v",
                    "unit": "pu",
                    "upstream": True,
                },
            ],
            "outputs": [{"name": "load_{idx}/v", "unit": "pu"}],
        }
    )

    below = grid.part(upstream=False).expanded([3, 5])
    above = grid.part(upstream=True).expanded([3, 5])

    assert [v.name for v in below.inputs] == ["load_3/p", "load_5/p"]
    assert [v.name for v in above.inputs] == ["load_3/v", "load_5/v"]
    assert above.outputs == ()


def _shipped(image: str) -> interface.Interface:
    return load._class_interface(image)


@pytest.mark.parametrize("child", ["house", "house_player", "grid"])
def test_the_shipped_interfaces_fit_a_grid_and_its_child(child: str) -> None:
    grid = _shipped("grid")

    below = grid.part(upstream=False)
    above = _shipped(child).part(upstream=True)

    assert interface.check_neighbours(below, [above]) == []
    assert interface.check_neighbours(above, [below]) == []


def test_the_shipped_house_and_controller_fit() -> None:
    house = _shipped("house").part(upstream=False)
    controller = _shipped("controller").part(upstream=False)

    assert interface.check_neighbours(house, [controller]) == []
    assert interface.check_neighbours(controller, [house]) == []


def test_a_house_on_two_loads_gets_the_keys_and_units_it_always_had() -> None:
    from cosim_toolbox.sims import FederateConfig, FederationConfig

    federation = FederationConfig("S", "A", "F", use_meta_db="json", use_data_db="csv")
    for name in ("g", "h"):
        federation.add_federate_config(FederateConfig(name, period=1))

    keys = load._wire_load_links(federation, "g", "h", "house", [4, 6])
    federation.define_io()
    helics_of = {n: federation.federates[n].helics.write_json() for n in ("g", "h")}

    assert keys == [
        "h/load_4/active_power",
        "h/load_4/reactive_power",
        "h/load_6/active_power",
        "h/load_6/reactive_power",
    ]
    sent = {e["key"]: e for e in helics_of["h"]["publications"]}
    assert sent["h/load_4/active_power"]["unit"] == "W"
    assert sent["h/load_6/reactive_power"]["unit"] == "VAr"
    assert helics_of["g"]["publications"][0]["unit"] == "pu"
    # nothing iterates here, so no link filters on change
    everything = helics_of["g"]["publications"] + helics_of["h"]["publications"]
    assert all("tolerance" not in e for e in everything)
    assert all("only_transmit_on_change" not in e for e in everything)
    assert {e["key"] for e in helics_of["g"]["subscriptions"]} == set(sent)


def test_a_value_both_children_read_is_published_once() -> None:
    from cosim_toolbox.sims import FederateConfig, FederationConfig

    federation = FederationConfig("S", "A", "F", use_meta_db="json", use_data_db="csv")
    for name in ("g", "a", "b"):
        federation.add_federate_config(FederateConfig(name, period=1))
    grid = interface.parse(
        {"class": "g", "outputs": [{"name": "voltage", "unit": "pu"}]}
    )
    reader = interface.parse(
        {"class": "r", "inputs": [{"name": "voltage", "unit": "pu"}]}
    )

    load._wire_interface_pair(federation, grid, "g", reader, "a")
    load._wire_interface_pair(federation, grid, "g", reader, "b")
    federation.define_io()

    sent = federation.federates["g"].helics.write_json()["publications"]
    assert len(sent) == 1
    for name in ("a", "b"):
        assert len(federation.federates[name].helics.write_json()["subscriptions"]) == 1


def test_the_template_names_are_the_ones_its_code_looks_for() -> None:
    import importlib.util

    template = interface.load(load._FEDERATES_DIR / "template/interface.yaml")
    spec = importlib.util.spec_from_file_location(
        "template_main", load._FEDERATES_DIR / "template/main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert [i.name for i in template.inputs] == [module._INPUT_SUFFIX]
    assert module._OUTPUT_SUFFIX in [o.name for o in template.outputs]


def test_a_class_without_an_interface_is_wired_as_before() -> None:
    """A recorder has no `interface.yaml`: it declares no records and must not fail."""
    from cosim_toolbox.sims import FederateConfig, FederationConfig

    federation = FederationConfig("S", "A", "F", use_meta_db="json", use_data_db="csv")
    for name in ("g", "r"):
        federation.add_federate_config(FederateConfig(name, period=1))

    keys = load._wire_grid_child(federation, "g", "r", "recorder_0", "recorder")

    assert keys == []


def test_a_class_that_iterates_with_a_tolerance_is_accepted() -> None:
    document = {
        "class": "a",
        "iterates": True,
        "outputs": [{"name": "x", "unit": "W", "tolerance": 0.1}],
    }

    parsed = interface.parse(document)

    assert parsed.iterates is True
    assert parsed.part(upstream=False).iterates is True
    assert parsed.expanded([1]).iterates is True


def _tree_with(federate_class: str) -> Tree:
    tree = Tree()
    tree.create_node("root", "root", data=None)
    tree.create_node("a", "a", parent="root", data={"class": federate_class})
    return tree


def test_the_tree_iterates_when_a_class_in_it_declares_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    iterating = interface.parse(
        {
            "class": "x",
            "iterates": True,
            "outputs": [{"name": "v", "unit": "W", "tolerance": 1}],
        }
    )
    monkeypatch.setattr(load, "_has_interface", lambda image: True)
    monkeypatch.setattr(load, "_class_interface", lambda image: iterating)

    assert load._federation_iterates(_tree_with("house")) is True


def test_the_tree_does_not_iterate_with_the_shipped_interfaces() -> None:
    assert load._federation_iterates(_tree_with("grid")) is False
    assert load._federation_iterates(_tree_with("recorder")) is False


@pytest.mark.parametrize("iterates, expected", [(True, True), (False, False)])
def test_the_waiting_grid_is_restrictive_only_when_something_iterates(
    iterates: bool, expected: bool
) -> None:
    from types import SimpleNamespace

    from cosim_toolbox.sims import FederationConfig

    federation = FederationConfig("S", "A", "F", use_meta_db="json", use_data_db="csv")
    ctx = SimpleNamespace(
        federation=federation, time_step=1, scenario_name="S", iterates=iterates
    )

    load._register_grid_federate(ctx, "g", "g", waits=True)  # type: ignore[arg-type]

    helics = federation.federates["g"].helics.write_json()
    assert bool(helics.get("restrictive_time_policy")) is expected
    assert helics["wait_for_current_time_update"] is True
