"""Unit tests for composegen's pure ETL helpers (extract/transform/load/monkeypatch)."""

from types import SimpleNamespace

from pathlib import Path

import pytest
import yaml
from treelib import Tree

from extract import add_to_tree, extract, validate_location_queries
from grid_files import expand_filename_placements
from transform import (
    battery_settings_from_node,
    process_general_config,
    validate_timeseries_coverage,
    validate_tree,
    wire_pub_sub,
)
from load import (
    _expand_child_instances,
    _grid_command,
    _grid_waits_for_current_time,
    _resolve_load_placement,
    _read_ochre_house_inputs,
    _resolve_placement,
    create_timeseries_tables,
    map_params_to_class,
)
import monkeypatch as compose_patch
from monkeypatch import _federate_docker, _service, define_yaml

# ---------------------------------------------------------------------------
# extract.add_to_tree
# ---------------------------------------------------------------------------


def test_add_to_tree_creates_root_node() -> None:
    tree = Tree()
    add_to_tree(tree, {"id": "grid1", "class": "grid", "name": "My Grid"})

    node = tree.get_node("grid1")
    assert node is not None
    assert node.tag == "My Grid"
    assert node.data["class"] == "grid"


def test_add_to_tree_nests_sub_federates_with_dotted_ids() -> None:
    tree = Tree()
    add_to_tree(
        tree,
        {
            "id": "grid1",
            "class": "grid",
            "sub_federates": [{"id": "load1", "class": "load"}],
        },
    )

    child = tree.get_node("grid1.load1")
    assert child is not None
    assert child.data["class"] == "load"
    assert tree.parent("grid1.load1").identifier == "grid1"


def test_add_to_tree_requires_id() -> None:
    tree = Tree()
    with pytest.raises(ValueError, match="'id'"):
        add_to_tree(tree, {"class": "grid"})


def test_add_to_tree_defaults_type_to_value() -> None:
    tree = Tree()
    add_to_tree(tree, {"id": "grid1", "class": "grid"})

    assert tree.get_node("grid1").data["type"] == "value"


def test_add_to_tree_turns_empty_strings_into_none() -> None:
    tree = Tree()
    add_to_tree(tree, {"id": "grid1", "class": "grid", "config": {"layout": ""}})

    assert tree.get_node("grid1").data["layout"] is None


# ---------------------------------------------------------------------------
# extract.validate_location_queries
# ---------------------------------------------------------------------------


def test_validate_location_queries_accepts_plz_only() -> None:
    validate_location_queries([{"plz": 91359}], "grid1")


def test_validate_location_queries_accepts_plz_kcid_bcid() -> None:
    validate_location_queries([{"plz": 91359, "kcid": 1, "bcid": 4}], "grid1")


def test_validate_location_queries_rejects_non_list() -> None:
    with pytest.raises(ValueError, match="list of query dicts"):
        validate_location_queries({"plz": 91359}, "grid1")


def test_validate_location_queries_rejects_non_dict_entry() -> None:
    with pytest.raises(ValueError, match="must be a dict"):
        validate_location_queries(["not-a-dict"], "grid1")


def test_validate_location_queries_requires_plz() -> None:
    with pytest.raises(ValueError, match="'plz'"):
        validate_location_queries([{"kcid": 1, "bcid": 4}], "grid1")


def test_validate_location_queries_requires_kcid_and_bcid_together() -> None:
    with pytest.raises(ValueError, match="both be specified or both omitted"):
        validate_location_queries([{"plz": 91359, "kcid": 1}], "grid1")


# ---------------------------------------------------------------------------
# transform.validate_tree
# ---------------------------------------------------------------------------


def _tree_with_root(data: dict) -> Tree:
    tree = Tree()
    tree.create_node(tag="root", identifier="root", data=data)
    return tree


def test_validate_tree_requires_class() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({}))


def test_validate_tree_rejects_unsupported_class() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "spaceship"}))


def test_validate_tree_grid_requires_layout_or_location() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "grid"}))


def test_validate_tree_grid_rejects_both_layout_and_location() -> None:
    with pytest.raises(ValueError):
        validate_tree(
            _tree_with_root(
                {"class": "grid", "layout": "a.xlsx", "location": [{"plz": 1}]}
            )
        )


def test_validate_tree_grid_with_layout_only_is_valid() -> None:
    validate_tree(_tree_with_root({"class": "grid", "layout": "a.xlsx"}))


def test_validate_tree_load_requires_electrical_or_heat_load() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "load"}))


def test_validate_tree_load_rejects_heat_load_only(capsys) -> None:
    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(_tree_with_root({"class": "load", "heat_load": "x.csv"}))

    assert "not implemented" in capsys.readouterr().out


def test_validate_tree_load_rejects_non_csv_electrical_load(capsys) -> None:
    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(_tree_with_root({"class": "load", "electrical_load": "H25"}))

    assert "Standard load" in capsys.readouterr().out


def test_validate_tree_load_with_csv_is_valid() -> None:
    validate_tree(_tree_with_root({"class": "load", "electrical_load": "x.csv"}))


def test_validate_tree_house_requires_model_and_exogenous_data() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "house"}))


_OCHRE_EPW_CONFIG = {
    "class": "ochre-house",
    "hpxml": "ochre/house.xml",
    "schedule": "ochre/schedule.csv",
    "weather": "ochre/weather.epw",
}
_OCHRE_CSV_CONFIG = {
    **_OCHRE_EPW_CONFIG,
    "weather": "sample_data.csv",
    "latitude": 48.14,
    "longitude": 11.58,
    "timezone": 1,
}


def test_validate_tree_ochre_house_with_epw_weather_is_valid() -> None:
    validate_tree(_tree_with_root(_OCHRE_EPW_CONFIG))


def test_validate_tree_ochre_house_with_csv_weather_and_location_is_valid() -> None:
    validate_tree(_tree_with_root(_OCHRE_CSV_CONFIG))


@pytest.mark.parametrize("missing", ["hpxml", "schedule", "weather"])
def test_validate_tree_ochre_house_requires_each_input_file(missing: str) -> None:
    config = {k: v for k, v in _OCHRE_EPW_CONFIG.items() if k != missing}

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root(config))


@pytest.mark.parametrize(
    "field, value",
    [("hpxml", "house.csv"), ("schedule", "schedule.xml"), ("weather", "weather.txt")],
)
def test_validate_tree_ochre_house_rejects_wrong_file_type(
    field: str, value: str
) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_OCHRE_EPW_CONFIG, field: value}))


@pytest.mark.parametrize("missing", ["latitude", "longitude", "timezone"])
def test_validate_tree_ochre_house_csv_weather_requires_location(
    missing: str,
) -> None:
    config = {k: v for k, v in _OCHRE_CSV_CONFIG.items() if k != missing}

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root(config))


def test_validate_tree_ochre_house_accepts_a_pv_capacity() -> None:
    validate_tree(_tree_with_root({**_OCHRE_EPW_CONFIG, "pv_capacity_kw": 4}))


def test_validate_tree_ochre_house_pv_on_csv_weather_requires_altitude() -> None:
    config = {**_OCHRE_CSV_CONFIG, "pv_capacity_kw": 4}

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root(config))

    validate_tree(_tree_with_root({**config, "altitude": 520}))


@pytest.mark.parametrize("value", [0, -2.5, "4", True])
def test_validate_tree_ochre_house_rejects_a_bad_pv_capacity(value: object) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_OCHRE_EPW_CONFIG, "pv_capacity_kw": value}))


_RC = {"resistance_k_per_w": 0.005, "capacitance_j_per_k": 3e7, "volume_m3": 400}
_OCHRE_RC_CONFIG = {
    "class": "ochre-house",
    "rc": _RC,
    "schedule": "ochre/schedule.csv",
    "weather": "ochre/weather.epw",
}


def test_validate_tree_ochre_house_with_rc_instead_of_hpxml_is_valid() -> None:
    validate_tree(_tree_with_root(_OCHRE_RC_CONFIG))


def test_validate_tree_ochre_house_rc_takes_a_heat_pump_size_and_a_setpoint() -> None:
    rc = {**_RC, "heating_capacity_w": 8000, "setpoint_c": 21}

    validate_tree(_tree_with_root({**_OCHRE_RC_CONFIG, "rc": rc}))


@pytest.mark.parametrize("hpxml", ["ochre/house.xml", "", None])
def test_validate_tree_ochre_house_refuses_hpxml_and_rc_together(hpxml) -> None:
    config = {**_OCHRE_RC_CONFIG, "hpxml": hpxml}

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root(config))


@pytest.mark.parametrize(
    "missing", ["resistance_k_per_w", "capacitance_j_per_k", "volume_m3"]
)
def test_validate_tree_ochre_house_rc_needs_every_number(missing: str) -> None:
    rc = {k: v for k, v in _RC.items() if k != missing}

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_OCHRE_RC_CONFIG, "rc": rc}))


@pytest.mark.parametrize(
    "rc",
    [
        {**_RC, "resistance_k_per_w": 0},
        {**_RC, "volume_m3": -5},
        {**_RC, "capacitance_j_per_k": "3e7"},
        {**_RC, "heating_capacity_w": True},
        {**_RC, "volume_m3": float("inf")},
        {**_RC, "setpoint_c": float("nan")},
        {**_RC, "resistence_k_per_w": 0.005},  # a typo is an unknown key, not ignored
        "0.005",
    ],
)
def test_validate_tree_ochre_house_rejects_a_bad_rc(rc: object) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_OCHRE_RC_CONFIG, "rc": rc}))


def test_validate_tree_ochre_house_rc_says_how_to_write_a_number_yaml_reads_as_text(
    capsys,
) -> None:
    rc = {**_RC, "capacitance_j_per_k": "3e7"}  # what YAML gives for 3e7

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_OCHRE_RC_CONFIG, "rc": rc}))

    assert "write 30000000" in capsys.readouterr().out


def test_validate_tree_ochre_house_refuses_an_rc_house_too_light_to_build(
    capsys,
) -> None:
    rc = {**_RC, "capacitance_j_per_k": 2e6}  # less than its own walls hold

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_OCHRE_RC_CONFIG, "rc": rc}))

    assert "cannot build its rc house" in capsys.readouterr().out


_BATTERY = {
    "class": "battery",
    "capacity": "5 kWh",
    "power": "2 kW",
}


_BAND = {"name": "band", "min_w": 350, "max_w": 350}


def _building_hems(*children: dict, **config: object) -> Tree:
    """A building-hems root with the given device sub-federates under it."""
    tree = _tree_with_root({"class": "building-hems", "strategy": _BAND, **config})
    for index, child in enumerate(children):
        tree.create_node(
            tag=child["class"],
            identifier=f"root.{child['class']}_{index}",
            parent="root",
            data=child,
        )
    return tree


_OCHRE_HOUSE = {"class": "ochre-house", **_OCHRE_EPW_CONFIG}


def test_validate_tree_building_hems_accepts_a_house_and_a_battery() -> None:
    validate_tree(_building_hems(_OCHRE_HOUSE, _BATTERY))


@pytest.mark.parametrize("iterate", [True, False])
def test_validate_tree_building_hems_accepts_either_mode(iterate: bool) -> None:
    validate_tree(_building_hems(_OCHRE_HOUSE, _BATTERY, iterate=iterate))


@pytest.mark.parametrize(
    "children",
    [
        [_OCHRE_HOUSE],
        [_BATTERY],
        [_OCHRE_HOUSE, _BATTERY, _BATTERY],
        [_OCHRE_HOUSE, _OCHRE_HOUSE, _BATTERY],
        [
            _OCHRE_HOUSE,
            _BATTERY,
            {"class": "pv", "max_production": 1, "capacity": "1 kW"},
        ],
    ],
)
def test_validate_tree_building_hems_needs_exactly_a_house_and_a_battery(
    children: list[dict],
) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_building_hems(*children))


@pytest.mark.parametrize(
    "strategy",
    [
        None,
        {},
        {"name": "mpc"},
        {"name": "band", "min_w": 350},
        {"name": "band", "min_w": "350", "max_w": 350},
        {"name": "band", "min_w": 400, "max_w": 300},
        {"name": "band", "min_w": 300, "max_w": 400, "target": 350},
    ],
)
def test_validate_tree_building_hems_refuses_a_bad_strategy(strategy: object) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_building_hems(_OCHRE_HOUSE, _BATTERY, strategy=strategy))


@pytest.mark.parametrize("iterate", ["yes", 1, None])
def test_validate_tree_building_hems_iterate_must_be_a_bool(iterate: object) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_building_hems(_OCHRE_HOUSE, _BATTERY, iterate=iterate))


def test_validate_tree_battery_under_an_ochre_house_points_to_the_hems(capsys) -> None:
    tree = _tree_with_root({"class": "ochre-house", **_OCHRE_EPW_CONFIG})
    tree.create_node(tag="b", identifier="root.b", parent="root", data=_BATTERY)

    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(tree)

    assert "building-hems" in capsys.readouterr().out


@pytest.mark.parametrize(
    "field, value",
    [("capacity", "5 kg"), ("capacity", "lots"), ("power", "0 kW"), ("power", 2)],
)
def test_validate_tree_battery_rejects_an_unreadable_quantity(
    field: str, value: object
) -> None:
    with pytest.raises(ValueError, match="validation failed"):
        validate_tree(_tree_with_root({**_BATTERY, field: value}))


@pytest.mark.parametrize(
    "capacity, power, kwh, kw",
    [
        ("5 kWh", "2 kW", 5.0, 2.0),
        ("5kWh", "2.5kW", 5.0, 2.5),
        ("800 Wh", "800 W", 0.8, 0.8),
        ("0.01 MWh", "0.002 MW", 10.0, 2.0),
    ],
)
def test_battery_settings_from_node_converts_units(
    capacity: str, power: str, kwh: float, kw: float
) -> None:
    assert battery_settings_from_node({"capacity": capacity, "power": power}) == {
        "capacity_kwh": pytest.approx(kwh),
        "max_power_kw": pytest.approx(kw),
    }


def _write_ochre_inputs(root, weather_name: str, weather_text: str) -> None:
    (root / "ochre").mkdir()
    (root / "ochre" / "house.xml").write_text("<HPXML/>")
    (root / "ochre" / "schedule.csv").write_text("occupants\n1.0\n")
    (root / weather_name).write_text(weather_text)


def test_read_ochre_house_inputs_reads_the_three_files(tmp_path) -> None:
    _write_ochre_inputs(tmp_path, "ochre/weather.epw", "LOCATION,Denver")

    document = _read_ochre_house_inputs(_OCHRE_EPW_CONFIG, "ochre-house_6", tmp_path)

    assert document["hpxml_xml"] == "<HPXML/>"
    assert document["schedule_csv"] == "occupants\n1.0\n"
    assert document["weather_text"] == "LOCATION,Denver"
    assert document["weather_file"] == "ochre/weather.epw"
    assert "weather_location" not in document


def test_read_ochre_house_inputs_stores_the_pv_capacity_only_when_set(
    tmp_path,
) -> None:
    _write_ochre_inputs(tmp_path, "ochre/weather.epw", "LOCATION,Denver")

    plain = _read_ochre_house_inputs(_OCHRE_EPW_CONFIG, "plain", tmp_path)
    solar = _read_ochre_house_inputs(
        {**_OCHRE_EPW_CONFIG, "pv_capacity_kw": 4}, "solar", tmp_path
    )

    assert "pv_capacity_kw" not in plain
    assert solar["pv_capacity_kw"] == 4.0


def test_read_ochre_house_inputs_stores_the_location_beside_csv_weather(
    tmp_path,
) -> None:
    _write_ochre_inputs(tmp_path, "sample_data.csv", "timestamp\n")

    document = _read_ochre_house_inputs(_OCHRE_CSV_CONFIG, "ochre-house_6", tmp_path)

    assert document["weather_location"] == {
        "latitude": 48.14,
        "longitude": 11.58,
        "timezone": 1.0,
    }


def test_read_ochre_house_inputs_names_the_missing_file(tmp_path) -> None:
    _write_ochre_inputs(tmp_path, "ochre/weather.epw", "x")
    (tmp_path / "ochre" / "house.xml").unlink()

    with pytest.raises(FileNotFoundError, match="hpxml"):
        _read_ochre_house_inputs(_OCHRE_EPW_CONFIG, "ochre-house_6", tmp_path)


def test_read_ochre_house_inputs_builds_the_hpxml_from_rc(tmp_path) -> None:
    (tmp_path / "ochre").mkdir()
    (tmp_path / "ochre" / "schedule.csv").write_text("occupants\n1.0\n")
    (tmp_path / "ochre" / "weather.epw").write_text("LOCATION,Denver")

    document = _read_ochre_house_inputs(_OCHRE_RC_CONFIG, "ochre-house_6", tmp_path)

    assert "<HPXML" in document["hpxml_xml"]
    zone = document["dwelling_args"]["Envelope"]["zones"]["Indoor"]
    assert zone["Thermal Mass Multiplier"] > 0
    assert document["schedule_csv"] == "occupants\n1.0\n"
    assert "0.005" in document["source_files"]["hpxml"]  # the R it was built from


def test_read_ochre_house_inputs_from_files_has_no_dwelling_args(tmp_path) -> None:
    _write_ochre_inputs(tmp_path, "ochre/weather.epw", "LOCATION,Denver")

    document = _read_ochre_house_inputs(_OCHRE_EPW_CONFIG, "ochre-house_6", tmp_path)

    assert "dwelling_args" not in document


def test_validate_tree_house_with_required_fields_is_valid() -> None:
    validate_tree(
        _tree_with_root(
            {"class": "house", "model": {"class": "1R1C"}, "exogenous_data": "x.csv"}
        )
    )


def test_validate_tree_pv_requires_capacity_and_max_production() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "pv"}))


def test_validate_tree_battery_requires_capacity_and_power() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "battery"}))


def test_validate_tree_hems_requires_control_strategy() -> None:
    with pytest.raises(ValueError):
        validate_tree(_tree_with_root({"class": "hems"}))


_HEMS = {"class": "hems", "control_strategy": "mpc"}
_CONTROLLER = {"class": "controller", "control_strategy": "mpc"}


def _house_tree() -> Tree:
    """A grid with one placed house, whose battery and controllers tests add."""
    tree = _tree_with_root({"class": "grid", "layout": "a.xlsx"})
    tree.create_node(
        tag="house",
        identifier="root.house_0",
        parent="root",
        data={
            "class": "house",
            "model": {"class": "1R1C"},
            "exogenous_data": "x.csv",
            "placement": 4,
        },
    )
    return tree


@pytest.mark.parametrize("controller", [_HEMS, _CONTROLLER], ids=["hems", "controller"])
def test_validate_tree_accepts_a_controller_under_a_house(controller) -> None:
    tree = _house_tree()
    tree.create_node(
        tag="c", identifier="root.house_0.c_0", parent="root.house_0", data=controller
    )

    validate_tree(tree)


@pytest.mark.parametrize("controller", [_HEMS, _CONTROLLER], ids=["hems", "controller"])
def test_validate_tree_rejects_a_controller_below_a_house_child(
    capsys, controller
) -> None:
    tree = _house_tree()
    tree.create_node(
        tag="battery",
        identifier="root.house_0.battery_0",
        parent="root.house_0",
        data={"class": "battery", "capacity": "5 kWh", "power": "5 kW"},
    )
    tree.create_node(
        tag="c",
        identifier="root.house_0.battery_0.c_0",
        parent="root.house_0.battery_0",
        data=controller,
    )

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    assert "sits under a 'battery' node" in capsys.readouterr().out


def test_validate_tree_controller_requires_control_strategy(capsys) -> None:
    tree = _house_tree()
    tree.create_node(
        tag="c",
        identifier="root.house_0.c_0",
        parent="root.house_0",
        data={"class": "controller"},
    )

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    assert "requires 'control_strategy'" in capsys.readouterr().out


def _mv_lv_tree(lv_data: dict, mv_data: dict | None = None) -> Tree:
    """An MV grid with one LV grid nested under it."""
    tree = Tree()
    tree.create_node(
        tag="mv",
        identifier="mv-grid_0",
        data=mv_data or {"class": "grid", "layout": "mv.xlsx"},
    )
    tree.create_node(
        tag="lv", identifier="mv-grid_0.lv-grid_0", parent="mv-grid_0", data=lv_data
    )
    return tree


def test_validate_tree_nested_grid_requires_placement(capsys) -> None:
    tree = _mv_lv_tree({"class": "grid", "layout": "lv.xlsx"})

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    printed = capsys.readouterr().out
    assert "mv-grid_0.lv-grid_0" in printed
    assert "requires 'placement'" in printed


def test_validate_tree_root_grid_rejects_placement(capsys) -> None:
    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(
            _tree_with_root({"class": "grid", "layout": "a.xlsx", "placement": 3})
        )

    assert "root grid" in capsys.readouterr().out


def test_validate_tree_nested_grid_rejects_location(capsys) -> None:
    tree = _mv_lv_tree({"class": "grid", "location": [{"plz": 91359}], "placement": 3})

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    assert "must use a 'layout'" in capsys.readouterr().out


_HOUSE = {"class": "house", "model": {"class": "1R1C"}, "exogenous_data": "x.csv"}
_LOAD = {"class": "load", "electrical_load": "x.csv"}
_PV = {"class": "pv", "capacity": "5 kW", "max_production": "x.csv"}


def _grid_with_child(child: dict) -> Tree:
    tree = _tree_with_root({"class": "grid", "layout": "a.xlsx"})
    tree.create_node(tag="child", identifier="root.child_0", parent="root", data=child)
    return tree


def test_validate_tree_names_a_pv_under_a_grid_before_its_placement(capsys) -> None:
    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(_grid_with_child(_PV))

    printed = capsys.readouterr().out
    assert "no standalone pv federate exists yet" in printed
    assert "placement" not in printed


def test_validate_tree_accepts_a_pv_under_a_house() -> None:
    tree = _grid_with_child({**_HOUSE, "placement": 4})
    tree.create_node(
        tag="pv", identifier="root.child_0.pv_0", parent="root.child_0", data=_PV
    )

    validate_tree(tree)


@pytest.mark.parametrize("child", [_HOUSE, _LOAD], ids=["house", "load"])
def test_validate_tree_requires_placement_under_a_grid(capsys, child) -> None:
    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(_grid_with_child(child))

    assert "requires 'placement'" in capsys.readouterr().out


@pytest.mark.parametrize("child", [_HOUSE, _LOAD], ids=["house", "load"])
def test_validate_tree_rejects_duplicate_placement_indices(capsys, child) -> None:
    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(_grid_with_child({**child, "placement": [4, 4]}))

    assert "duplicate indices" in capsys.readouterr().out


def test_validate_tree_grid_under_non_grid_is_rejected(capsys) -> None:
    tree = Tree()
    tree.create_node(
        tag="house",
        identifier="house_0",
        data={"class": "house", "model": {"class": "1R1C"}, "exogenous_data": "x.csv"},
    )
    tree.create_node(
        tag="lv",
        identifier="house_0.lv-grid_0",
        parent="house_0",
        data={"class": "grid", "layout": "lv.xlsx", "placement": 3},
    )

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    printed = capsys.readouterr().out
    assert "house_0.lv-grid_0" in printed
    assert "never be wired" in printed


@pytest.mark.parametrize("placement", ["all", [-1], [], [1, 1], [1, "a"], -1, True])
def test_validate_tree_nested_grid_rejects_invalid_placement_shape(
    placement, capsys
) -> None:
    tree = _mv_lv_tree({"class": "grid", "layout": "lv.xlsx", "placement": placement})

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    assert "invalid placement" in capsys.readouterr().out


@pytest.mark.parametrize("placement", [3, 0, [3, 7], "fill"])
def test_validate_tree_nested_grid_with_valid_placement_is_valid(placement) -> None:
    validate_tree(
        _mv_lv_tree({"class": "grid", "layout": "lv.xlsx", "placement": placement})
    )


def test_validate_tree_reports_every_grid_nesting_problem_together(capsys) -> None:
    tree = _mv_lv_tree(
        {"class": "grid", "location": [{"plz": 1}]},
        mv_data={"class": "grid", "layout": "mv.xlsx", "placement": 2},
    )

    with pytest.raises(ValueError, match="Configuration validation failed"):
        validate_tree(tree)

    printed = capsys.readouterr().out
    assert "root grid" in printed
    assert "requires 'placement'" in printed
    assert "must use a 'layout'" in printed


def test_validate_tree_collects_every_error_before_raising(capsys) -> None:
    tree = Tree()
    tree.create_node(tag="grid1", identifier="grid1", data={"class": "grid"})
    tree.create_node(
        tag="hems1",
        identifier="hems1",
        parent="grid1",
        data={"class": "hems"},
    )

    with pytest.raises(ValueError):
        validate_tree(tree)

    printed = capsys.readouterr().out
    assert "[Grid]" in printed
    assert "[HEMS]" in printed


# ---------------------------------------------------------------------------
# transform.validate_timeseries_coverage
# ---------------------------------------------------------------------------


def _player_covering(tmp_path: Path, seconds: int) -> Tree:
    """A load player whose CSV runs from 0 to ``seconds`` in 900 s rows."""
    rows = "\n".join(f"{t},1000.0,0.0" for t in range(0, seconds + 1, 900))
    (tmp_path / "profile.csv").write_text(f"timestamp,power,reactive\n{rows}\n")
    return _tree_with_root({"class": "load", "electrical_load": "profile.csv"})


@pytest.mark.parametrize(
    "general",
    [
        # 5400 s from 00:30: a CSV covering 3600 s is short however the times
        # are spelled. Both forms used to slip through: the numeric one was
        # sized as end - start of a relative end, the ISO one never checked.
        {"start_time": 1800, "end_time": 7200},
        {"start_time": "2023-01-01T00:30:00", "end_time": "2023-01-01T02:00:00"},
        {"start_time": 1800, "duration": 5400},
    ],
)
def test_coverage_check_uses_the_resolved_duration(
    tmp_path: Path, general: dict
) -> None:
    tree = _player_covering(tmp_path, 3600)
    cfg = process_general_config({**general, "time_step": 900})

    with pytest.raises(ValueError, match="coverage"):
        validate_timeseries_coverage(tree, cfg, tmp_path)

    validate_timeseries_coverage(_player_covering(tmp_path, 5400), cfg, tmp_path)


# ---------------------------------------------------------------------------
# transform.process_general_config
# ---------------------------------------------------------------------------


def test_process_general_config_requires_end_time_or_duration() -> None:
    with pytest.raises(ValueError, match="'end_time' or 'duration'"):
        process_general_config({})
    with pytest.raises(ValueError, match="'end_time' or 'duration'"):
        process_general_config({"start_time": 0})


def test_process_general_config_defaults_start_time() -> None:
    cfg = process_general_config({"end_time": 3600})

    assert cfg["start_time"] == "2023-01-01T00:00:00"


def test_process_general_config_converts_numeric_start_time_to_iso() -> None:
    cfg = process_general_config({"start_time": 3600, "end_time": 7200})

    assert cfg["start_time"] == "2023-01-01T01:00:00"


def test_process_general_config_defaults_time_step_to_one() -> None:
    cfg = process_general_config({"end_time": 3600})

    assert cfg["time_step"] == 1


def test_process_general_config_narrows_whole_number_float_time_step() -> None:
    cfg = process_general_config({"end_time": 3600, "time_step": 60.0})

    assert cfg["time_step"] == 60
    assert isinstance(cfg["time_step"], int)


def test_process_general_config_rejects_fractional_time_step() -> None:
    with pytest.raises(ValueError, match="whole number"):
        process_general_config({"end_time": 3600, "time_step": 1.5})


def test_process_general_config_numeric_end_time_is_absolute() -> None:
    cfg = process_general_config({"start_time": 1800, "end_time": 7200})

    assert cfg["start_time"] == "2023-01-01T00:30:00"
    assert cfg["end_time"] == "2023-01-01T02:00:00"
    assert cfg["duration"] == 5400


def test_process_general_config_duration_alone_starts_at_zero() -> None:
    cfg = process_general_config({"duration": 3600})

    assert cfg["start_time"] == "2023-01-01T00:00:00"
    assert cfg["end_time"] == "2023-01-01T01:00:00"
    assert cfg["duration"] == 3600


@pytest.mark.parametrize(
    "general",
    [
        {"start_time": 1800, "duration": 5400},
        {"end_time": 7200, "duration": 5400},
        {"start_time": "2023-01-01T00:30:00", "end_time": "2023-01-01T02:00:00"},
    ],
)
def test_process_general_config_any_two_fix_the_third(general: dict) -> None:
    cfg = process_general_config(general)

    assert (cfg["start_time"], cfg["end_time"], cfg["duration"]) == (
        "2023-01-01T00:30:00",
        "2023-01-01T02:00:00",
        5400,
    )


def test_process_general_config_refuses_all_three() -> None:
    # Even a consistent triple: two always fix the third, so a third can only
    # agree or silently contradict.
    with pytest.raises(ValueError, match="at most two"):
        process_general_config({"start_time": 0, "end_time": 3600, "duration": 3600})


@pytest.mark.parametrize(
    "general",
    [
        {"start_time": 3600, "end_time": 3600},
        {"start_time": 7200, "end_time": 3600},
        {"duration": 0},
    ],
)
def test_process_general_config_refuses_an_empty_or_reversed_run(
    general: dict,
) -> None:
    with pytest.raises(ValueError, match="end after it starts"):
        process_general_config(general)


def test_process_general_config_refuses_a_utc_offset() -> None:
    with pytest.raises(ValueError, match="UTC offset"):
        process_general_config({"end_time": "2023-01-01T02:00:00+01:00"})


def test_process_general_config_accepts_unquoted_yaml_times() -> None:
    # yaml.safe_load turns unquoted ISO times into date / datetime objects.
    general = yaml.safe_load("start_time: 2023-01-01T00:30:00\nend_time: 2023-01-02")
    cfg = process_general_config(general)

    assert cfg["start_time"] == "2023-01-01T00:30:00"
    assert cfg["end_time"] == "2023-01-02T00:00:00"
    assert cfg["duration"] == 84600


@pytest.mark.parametrize("value", ["", "now", "tomorrow"])
def test_process_general_config_refuses_non_iso_strings(value: str) -> None:
    with pytest.raises(ValueError, match="not an ISO 8601 time"):
        process_general_config({"start_time": value, "end_time": 3600})


def test_process_general_config_normalises_a_bare_date() -> None:
    cfg = process_general_config({"end_time": "2023-01-02"})

    assert cfg["end_time"] == "2023-01-02T00:00:00"
    assert cfg["duration"] == 86400


def test_process_general_config_accepts_iso_end_time() -> None:
    cfg = process_general_config({"end_time": "2023-01-01T02:00:00"})

    assert cfg["end_time"] == "2023-01-01T02:00:00"


# ---------------------------------------------------------------------------
# transform.wire_pub_sub
# ---------------------------------------------------------------------------


def _grid_load_tree() -> Tree:
    tree = Tree()
    tree.create_node(tag="grid1", identifier="grid1", data={"class": "grid"})
    tree.create_node(
        tag="load1", identifier="grid1.load1", parent="grid1", data={"class": "load"}
    )
    return tree


def test_wire_pub_sub_wires_grid_and_load_power_and_voltage() -> None:
    tree = _grid_load_tree()
    wire_pub_sub(tree)

    grid_data = tree.get_node("grid1").data
    load_data = tree.get_node("grid1.load1").data

    assert grid_data["subscriptions"]["grid1.load1/active_power"] == "W"
    assert grid_data["subscriptions"]["grid1.load1/reactive_power"] == "VAr"
    assert grid_data["publications"]["grid1.load1/voltage"] == "pu"

    assert load_data["publications"]["grid1.load1/active_power"] == "W"
    assert load_data["publications"]["grid1.load1/reactive_power"] == "VAr"
    assert load_data["subscriptions"]["grid1.load1/voltage"] == "pu"


def test_wire_pub_sub_wires_house_control_topic() -> None:
    tree = Tree()
    tree.create_node(tag="grid1", identifier="grid1", data={"class": "grid"})
    tree.create_node(
        tag="house1",
        identifier="grid1.house1",
        parent="grid1",
        data={"class": "house"},
    )

    wire_pub_sub(tree)

    grid_data = tree.get_node("grid1").data
    house_data = tree.get_node("grid1.house1").data

    assert grid_data["publications"]["grid1.house1/control"] == "json"
    assert house_data["subscriptions"]["grid1.house1/control"] == "json"


def test_wire_pub_sub_is_idempotent_across_calls() -> None:
    tree = _grid_load_tree()
    wire_pub_sub(tree)
    wire_pub_sub(tree)

    grid_data = tree.get_node("grid1").data
    assert len(grid_data["subscriptions"]) == 2
    assert len(grid_data["publications"]) == 1


# ---------------------------------------------------------------------------
# load._resolve_placement / _resolve_load_placement
# ---------------------------------------------------------------------------

_LOADS = [(0, "load_0", 1), (1, "load_1", 2), (2, "load_2", 3)]


def test_resolve_placement_fill_returns_all_indices() -> None:
    assert _resolve_placement("fill", _LOADS) == [0, 1, 2]


def test_resolve_placement_fill_excludes_claimed_indices() -> None:
    assert _resolve_placement("fill", _LOADS, exclude={1}) == [0, 2]


def test_resolve_placement_single_int() -> None:
    assert _resolve_placement(1, _LOADS) == [1]


def test_resolve_placement_list_of_ints() -> None:
    assert _resolve_placement([0, 2], _LOADS) == [0, 2]


def test_resolve_placement_rejects_unknown_index() -> None:
    with pytest.raises(ValueError, match="does not exist"):
        _resolve_placement([99], _LOADS)


def test_resolve_placement_rejects_unsupported_value() -> None:
    with pytest.raises(ValueError, match="Unsupported placement"):
        _resolve_placement("bogus", _LOADS)


def test_resolve_load_placement_rejects_grid_with_no_loads() -> None:
    with pytest.raises(ValueError, match="has no loads"):
        _resolve_load_placement("fill", [], "child1", "load", "grid1")


def test_resolve_load_placement_rejects_fill_with_everything_claimed() -> None:
    with pytest.raises(ValueError, match="resolved to no pandapower load index"):
        _resolve_load_placement(
            "fill", _LOADS, "child1", "load", "grid1", exclude={0, 1, 2}
        )


def test_resolve_load_placement_returns_resolved_indices() -> None:
    assert _resolve_load_placement(1, _LOADS, "child1", "load", "grid1") == [1]


# ---------------------------------------------------------------------------
# load._expand_child_instances
# ---------------------------------------------------------------------------


def test_expand_child_instances_keeps_load_player_as_one_instance() -> None:
    assert _expand_child_instances("loadhouse_0", "load", [0, 1, 2]) == [
        ("loadhouse_0", [0, 1, 2])
    ]


def test_expand_child_instances_splits_grid_per_load_index() -> None:
    result = _expand_child_instances("lv-grid_0", "grid", [3, 7])

    assert result == [("lv-grid_3", [3]), ("lv-grid_7", [7])]


def test_expand_child_instances_grid_requires_load_indices() -> None:
    with pytest.raises(ValueError, match="Grid 'lv-grid_0'.*no pandapower load"):
        _expand_child_instances("lv-grid_0", "grid", None)


def test_expand_child_instances_splits_house_per_load_index() -> None:
    result = _expand_child_instances("house_0", "house", [4, 6])

    assert result == [("house_4", [4]), ("house_6", [6])]


def test_expand_child_instances_splits_ochre_house_per_load_index() -> None:
    result = _expand_child_instances("ochre-house_0", "ochre-house", [4, 6])

    assert result == [("ochre-house_4", [4]), ("ochre-house_6", [6])]


def test_expand_child_instances_house_requires_load_indices() -> None:
    with pytest.raises(ValueError, match="no pandapower load index"):
        _expand_child_instances("house_0", "house", [])


def test_expand_child_instances_house_requires_load_indices_none() -> None:
    with pytest.raises(ValueError):
        _expand_child_instances("house_0", "house", None)


# ---------------------------------------------------------------------------
# load.map_params_to_class
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "federate_class,expected_image",
    [
        ("grid", "grid"),
        ("house", "house"),
        ("ochre-house", "ochre_house"),
        ("building-hems", "building_hems"),
        ("load", "house_player"),
        ("house_player", "house_player"),
        ("pv", "house"),
        ("battery", "battery"),
        ("hems", "controller"),
        ("controller", "controller"),
        ("recorder", "recorder"),
    ],
)
def test_map_params_to_class_known_classes(federate_class, expected_image) -> None:
    assert map_params_to_class(federate_class)["image"] == expected_image


def test_map_params_to_class_unknown_class_falls_back_to_default_image() -> None:
    mapped = map_params_to_class("spaceship")

    assert mapped == {"image": "cosim-cst:latest", "command": "python3 main.py"}


# ---------------------------------------------------------------------------
# load._grid_waits_for_current_time
# ---------------------------------------------------------------------------


def test_grid_waits_for_current_time_only_with_exactly_one_root_grid() -> None:
    assert _grid_waits_for_current_time(1) is True
    assert _grid_waits_for_current_time(0) is False
    assert _grid_waits_for_current_time(2) is False


# ---------------------------------------------------------------------------
# load._grid_command
# ---------------------------------------------------------------------------


def test_grid_command_passes_net_key_separately_from_federate_name() -> None:
    cmd = _grid_command("python3 main.py", "Scn_20260101_000000", "lv-grid_3", "lv")

    assert cmd == (
        "python3 main.py --scenario Scn_20260101_000000 "
        "--federate_name lv-grid_3 --net_key lv"
    )


# ---------------------------------------------------------------------------
# load.create_timeseries_tables
# ---------------------------------------------------------------------------


class _FakeTimeseriesManager:
    def __init__(self, connects: bool) -> None:
        self.connects = connects
        self.created: list[str] = []
        self.disconnected = False
        self.factory_args: tuple[str, ...] = ()
        self.writer = SimpleNamespace(_ensure_table_exists=self.created.append)

    def connect(self) -> bool:
        return self.connects

    def disconnect(self) -> None:
        self.disconnected = True


def _patch_timeseries_manager(monkeypatch, manager: _FakeTimeseriesManager) -> None:
    import cosim_toolbox.dbms

    def factory(*args: str) -> _FakeTimeseriesManager:
        manager.factory_args = args
        return manager

    monkeypatch.setattr(cosim_toolbox.dbms, "create_timeseries_manager", factory)


def test_create_timeseries_tables_creates_every_cst_type(monkeypatch) -> None:
    from cosim_toolbox.dbms.postgresql_timeseries import type_mapping

    manager = _FakeTimeseriesManager(connects=True)
    _patch_timeseries_manager(monkeypatch, manager)

    create_timeseries_tables("FreshAnalysis")

    assert manager.factory_args == ("postgres", "FreshAnalysis")
    assert manager.created == list(type_mapping)
    assert manager.disconnected


def test_create_timeseries_tables_propagates_a_failed_table(monkeypatch) -> None:
    manager = _FakeTimeseriesManager(connects=True)

    def fail(table_name: str) -> None:
        raise RuntimeError(f"cannot create {table_name}")

    manager.writer = SimpleNamespace(_ensure_table_exists=fail)
    _patch_timeseries_manager(monkeypatch, manager)

    with pytest.raises(RuntimeError, match="cannot create"):
        create_timeseries_tables("FreshAnalysis")

    assert manager.disconnected


def test_create_timeseries_tables_raises_when_connect_fails(monkeypatch) -> None:
    _patch_timeseries_manager(monkeypatch, _FakeTimeseriesManager(connects=False))

    with pytest.raises(RuntimeError, match="FreshAnalysis"):
        create_timeseries_tables("FreshAnalysis")


# ---------------------------------------------------------------------------
# monkeypatch._service / _federate_docker
# ---------------------------------------------------------------------------


def test_service_uses_federates_subdir_context_for_regular_images() -> None:
    svc = _service("lv-grid", "grid", ["", "python3 main.py"], 3, depends="helics")

    assert "  lv-grid:\n" in svc
    assert '    image: "grid"\n' in svc
    assert "      context: ../federates/grid\n" in svc
    assert "      dockerfile: Dockerfile\n" in svc
    assert "    depends_on:\n      - helics\n" in svc
    assert '    command: /bin/bash -c "python3 main.py"\n' in svc


def test_service_uses_repo_root_context_for_house_and_controller() -> None:
    svc = _service("house_4", "house", ["", "python3 house/main.py"], 3)

    assert "      context: ..\n" in svc
    assert "      dockerfile: federates/house/Dockerfile\n" in svc


@pytest.mark.parametrize("image", ["battery", "ochre_house"])
def test_service_gives_device_images_the_hems_build_context(image: str) -> None:
    svc = _service("device", image, ["", "python3 main.py"], 3)

    assert (
        "      additional_contexts:\n        hems: ../federates/building_hems\n" in svc
    )


def test_service_gives_other_images_no_additional_context() -> None:
    assert "additional_contexts" not in _service("g", "grid", ["", "x"], 3)
    assert "additional_contexts" not in _service("h", "building_hems", ["", "x"], 3)


def test_service_omits_environment_block_when_params_empty() -> None:
    svc = _service("helics", "broker", ["", "helics_broker"], 2)

    assert "environment:" not in svc


def test_service_includes_environment_block_when_params_given() -> None:
    svc = _service("lv-grid", "grid", ["      FOO: bar\n", "python3 main.py"], 3)

    assert "    environment:\n      FOO: bar\n" in svc


def test_service_omits_depends_on_when_none() -> None:
    svc = _service("helics", "broker", ["", "helics_broker"], 2, depends=None)

    assert "depends_on" not in svc


def test_service_without_build_only_runs_the_image() -> None:
    svc = _service("lv-grid_3", "grid", ["", "python3 main.py"], 4, build=False)

    assert '    image: "grid"\n' in svc
    assert "build:" not in svc
    assert "context:" not in svc
    assert "    pull_policy: never\n" in svc


class _FakeMetadataManager:
    """Serves one scenario and its federation, as CST's metadata manager would."""

    def __init__(self, federates: dict[str, dict[str, str]]) -> None:
        self.federates = federates

    def __enter__(self) -> "_FakeMetadataManager":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read_scenario(self, name: str) -> dict[str, str]:
        return {"analysis": "Analysis", "federation": "Federation"}

    def read_federation(self, name: str) -> dict[str, dict]:
        return {"federation": self.federates}


def _generated_services(monkeypatch, tmp_path, federates: dict) -> dict:
    """Run define_yaml over ``federates`` and return the services it wrote."""
    monkeypatch.setattr(
        compose_patch,
        "create_metadata_manager",
        lambda backend: _FakeMetadataManager(federates),
    )
    monkeypatch.chdir(tmp_path)

    define_yaml("Scenario", use_meta_db="json")

    return yaml.safe_load((tmp_path / "generated" / "docker-compose.yaml").read_text())[
        "services"
    ]


def _grid(name: str) -> dict[str, str]:
    return {
        "image": "grid",
        "command": f"python3 main.py --scenario S --federate_name {name} "
        f"--net_key {name}",
    }


def _player(name: str) -> dict[str, str]:
    return {
        "image": "house_player",
        "command": f"python3 main.py --scenario S --federate_name {name} "
        f"--timeseries /data/{name}.csv",
    }


def test_define_yaml_runs_siblings_of_one_image_in_one_service(
    monkeypatch, tmp_path
) -> None:
    # The full ÜZW federation at one container per federate needed ~66 GB:
    # every grid loaded pandapower, numba and CST on its own.
    federates = {
        "hv": _grid("hv"),
        "hv.mv_0": _grid("hv.mv_0"),
        "hv.mv_1": _grid("hv.mv_1"),
        "hv.mv_0.lv_3": _grid("hv.mv_0.lv_3"),
        "hv.mv_0.lv_5": _grid("hv.mv_0.lv_5"),
        "hv.mv_0.lv_3.houses": _player("hv.mv_0.lv_3.houses"),
        "hv.mv_0.lv_5.houses": _player("hv.mv_0.lv_5.houses"),
    }

    services = _generated_services(monkeypatch, tmp_path, federates)

    assert list(services) == [
        "helics",
        "hv",
        "hv.grid-group",
        "hv.mv_0.grid-group",
        "hv.mv_0.lv_3.houses",
        "hv.mv_0.lv_5.houses",
    ]
    assert services["hv.grid-group"]["command"] == (
        '/bin/bash -c "python3 main.py --scenario S '
        "--federate_name hv.mv_0 --net_key hv.mv_0 "
        '--federate_name hv.mv_1 --net_key hv.mv_1"'
    )
    assert services["hv.mv_0.lv_3.houses"]["command"] == (
        f'/bin/bash -c "{federates["hv.mv_0.lv_3.houses"]["command"]}"'
    )
    # The broker waits for every federate, not for every container.
    assert f"-f {len(federates)} " in services["helics"]["command"]


def test_define_yaml_keeps_one_service_per_federate_for_other_images(
    monkeypatch, tmp_path
) -> None:
    # The house entry point runs one federate per process.
    federates = {
        "lv": _grid("lv"),
        "lv.house_4": {"image": "house", "command": "python3 house/main.py"},
        "lv.house_6": {"image": "house", "command": "python3 house/main.py"},
    }

    services = _generated_services(monkeypatch, tmp_path, federates)

    assert list(services) == ["helics", *federates]


def test_define_yaml_refuses_a_group_named_like_a_federate(
    monkeypatch, tmp_path
) -> None:
    federates = {
        "mv": _grid("mv"),
        "mv.lv_1": _grid("mv.lv_1"),
        "mv.lv_2": _grid("mv.lv_2"),
        "mv.grid-group": _player("mv.grid-group"),
    }

    with pytest.raises(ValueError, match="mv.grid-group"):
        _generated_services(monkeypatch, tmp_path, federates)


def test_define_yaml_refuses_siblings_with_different_entry_points(
    monkeypatch, tmp_path
) -> None:
    other = _grid("mv.lv_2")
    other["command"] = other["command"].replace("--scenario S", "--scenario T")
    federates = {"mv": _grid("mv"), "mv.lv_1": _grid("mv.lv_1"), "mv.lv_2": other}

    with pytest.raises(ValueError, match="not an entry point"):
        _generated_services(monkeypatch, tmp_path, federates)


def test_define_yaml_builds_each_image_once(monkeypatch, tmp_path) -> None:
    # Compose builds once per service that has a build section: with one on
    # every service, a large federation started one build per federate of the
    # same few images and BuildKit lost jobs.
    federates = {
        "mv": _grid("mv"),
        "mv.lv_1": _grid("mv.lv_1"),
        "mv.lv_1.loads": _player("mv.lv_1.loads"),
        "mv.lv_2": _grid("mv.lv_2"),
        "mv.lv_2.loads": _player("mv.lv_2.loads"),
    }
    services = _generated_services(monkeypatch, tmp_path, federates)

    assert list(services) == [
        "helics",
        "mv",
        "mv.grid-group",
        "mv.lv_1.loads",
        "mv.lv_2.loads",
    ]
    builders = {name for name, svc in services.items() if "build" in svc}
    assert builders == {"helics", "mv", "mv.lv_1.loads"}
    for name, svc in services.items():
        if name not in builders:
            assert svc["pull_policy"] == "never"
    built = [services[name]["image"] for name in builders]
    assert sorted(built) == sorted(set(built))


def test_federate_docker_points_broker_address_at_compose_service_name() -> None:
    calls: dict[str, str] = {}
    stub = SimpleNamespace(
        helics=SimpleNamespace(config=lambda key, value: calls.setdefault(key, value))
    )

    _federate_docker(stub)

    assert calls == {"broker_address": "helics"}


# ---------------------------------------------------------------------------
# grid_files.expand_filename_placements
# ---------------------------------------------------------------------------


def _touch(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")


def _filename_child(**config) -> dict:
    return {
        "id": "lv_0",
        "class": "grid",
        "config": {"placement": "filename", **config},
        "sub_federates": [
            {"id": "houses_0", "class": "load", "config": {"placement": "fill"}}
        ],
    }


def _mv_root(*children: dict) -> dict:
    return {
        "id": "mv",
        "class": "grid",
        "config": {"layout": "grids/mv.json"},
        "sub_federates": list(children),
    }


def test_filename_placement_makes_one_grid_per_file(tmp_path) -> None:
    _touch(tmp_path, "grids/mv.json", "grids/mv/load_12.json", "grids/mv/load_3.json")

    root = expand_filename_placements(_mv_root(_filename_child()), tmp_path)

    lv_3, lv_12 = root["sub_federates"]
    assert (lv_3["id"], lv_3["config"]) == (
        "lv_3",
        {"placement": 3, "layout": "grids/mv/load_3.json"},
    )
    assert (lv_12["id"], lv_12["config"]["placement"]) == ("lv_12", 12)
    assert lv_3["sub_federates"] == lv_12["sub_federates"]
    assert lv_3["sub_federates"] is not lv_12["sub_federates"]


def test_filename_placement_nests_through_subfolders(tmp_path) -> None:
    _touch(
        tmp_path,
        "grids/mv.json",
        "grids/mv/load_1.json",
        "grids/mv/load_1/load_7.json",
        "grids/mv/load_2.json",
        "grids/mv/load_2/load_7.json",
    )
    mid = _filename_child()
    mid["id"] = "mid"
    mid["sub_federates"] = [_filename_child()]

    root = expand_filename_placements(_mv_root(mid), tmp_path)

    layouts = {
        (m["id"], lv["id"]): lv["config"]["layout"]
        for m in root["sub_federates"]
        for lv in m["sub_federates"]
    }
    assert layouts == {
        ("mid_1", "lv_7"): "grids/mv/load_1/load_7.json",
        ("mid_2", "lv_7"): "grids/mv/load_2/load_7.json",
    }


def test_filename_placement_leaves_the_input_untouched(tmp_path) -> None:
    _touch(tmp_path, "grids/mv.json", "grids/mv/load_0.json")
    federation = _mv_root(_filename_child())

    expand_filename_placements(federation, tmp_path)

    assert federation == _mv_root(_filename_child())


@pytest.mark.parametrize(
    "files, error, match",
    [
        ([], FileNotFoundError, r"grids/mv does not exist"),
        (["grids/mv/notes.txt"], ValueError, r"not load_<idx>\.json.*notes\.txt"),
        (["grids/mv/load_05.json"], ValueError, r"load_05\.json"),
    ],
)
def test_filename_placement_refuses_a_bad_folder(tmp_path, files, error, match) -> None:
    _touch(tmp_path, "grids/mv.json", *files)

    with pytest.raises(error, match=match):
        expand_filename_placements(_mv_root(_filename_child()), tmp_path)


def test_filename_placement_refuses_an_empty_folder(tmp_path) -> None:
    _touch(tmp_path, "grids/mv.json")
    (tmp_path / "grids/mv/load_4").mkdir(parents=True)

    with pytest.raises(ValueError, match=r"no load_<idx>\.json"):
        expand_filename_placements(_mv_root(_filename_child()), tmp_path)


@pytest.mark.parametrize(
    "child, parent_config, match",
    [
        ({**_filename_child(), "class": "load"}, None, r"only a grid"),
        (_filename_child(layout="x.json"), None, r"sets its own source"),
        (_filename_child(), {"location": [{"plz": 1}]}, r"parent grid with a local"),
        ({**_filename_child(), "id": None}, None, r"requires an 'id'"),
    ],
)
def test_filename_placement_refuses_a_bad_node(
    tmp_path, child, parent_config, match
) -> None:
    root = _mv_root(child)
    if parent_config is not None:
        root["config"] = parent_config

    with pytest.raises(ValueError, match=match):
        expand_filename_placements(root, tmp_path)


def test_extract_builds_the_tree_from_filename_placed_grids(tmp_path) -> None:
    _touch(tmp_path, "grids/mv.json", "grids/mv/load_4.json", "grids/mv/load_9.json")
    config = tmp_path / "experiment.yml"
    config.write_text(yaml.safe_dump({"federation": _mv_root(_filename_child())}))

    extracted = extract(config, tmp_path, tmp_path)

    assert set(extracted.grid_nodes) == {"mv", "mv.lv_4", "mv.lv_9"}
    assert extracted.tree.contains("mv.lv_9.houses_0")
    assert extracted.raw_config["federation"] == _mv_root(_filename_child())
