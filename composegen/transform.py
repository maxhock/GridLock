"""ETL stage 2: validate the extracted config and wire the federates' HELICS topics."""

from __future__ import annotations

import re
import copy
import math
import os
import pandas as pd
from datetime import datetime

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from omegaconf import DictConfig, OmegaConf
from treelib import Tree

from extract import ExtractedConfig
from rc_cube import RcCube, RcCubeError, rc_cube
from run_window import resolve_run_window


ConfigMode = Literal["legacy", "tree"]


@dataclass
class TransformedConfig:
    """A validated federation, ready for `load.py` to write out."""

    mode: ConfigMode
    conf: DictConfig | None = None
    tree: Tree | None = None
    general_cfg: dict[str, Any] | None = None
    output_path: Any = None
    data_input_path: Any = None
    config_path: str | None = None


# Steps of load/PV/price forecast the HEMS optimises over. composegen owns this
# number: it decides how much exogenous data a house with a HEMS needs, and it
# is passed to the controller federate on the command line so the two cannot
# disagree. federates/controller/main.py only falls back to its own default
# when run by hand.
MPC_FORECAST_HORIZON_STEPS = 24

# Classes that simulate one building and are wired the same way: per-load power,
# plus the `state`/`control` groups.
BUILDING_CLASSES = {"house", "ochre-house"}

# The energy manager of one building: a HEMS federate with the building's devices (an
# ochre-house as the thermal envelope, a battery) under it. It is the one federate of
# the building that talks to the grid, so it is placed on a load like a house is.
HEMS_BUILDING_CLASS = "building-hems"

SUPPORTED_TREE_CLASSES = {
    "grid",
    "house",
    "ochre-house",
    HEMS_BUILDING_CLASS,
    "load",
    "pv",
    "battery",
    "hems",
    "controller",
    "recorder",
    "empty",
}

# Both names run the same controller federate, which drives exactly one house.
HOUSE_CONTROLLER_CLASSES = {"hems", "controller"}

# Classes that occupy a pandapower load index rather than sitting on a bare
# bus. The grid identifies incoming power by the `load_<idx>` segment of the
# HELICS key, so anything that injects or draws power has to be placed here to
# reach the power flow at all. Generation is no exception - a PV plant is a
# negative load, and a battery is a load of either sign. So is a nested grid:
# an LV grid hangs off an MV grid as an aggregate load, with its slack bus
# standing in for that load.
LOAD_PLACED_CLASSES = {
    "load",
    "pv",
    "battery",
    "grid",
    HEMS_BUILDING_CLASS,
    *BUILDING_CLASSES,
}

# Classes that can be placed in a grid but have no federate of their own yet.
# Their physics currently lives inside the house simulator, and
# `map_params_to_class` maps them to the *house* image, so generating one
# would start a house simulation with no exogenous dataset and fail at
# startup with an unrelated message.
UNIMPLEMENTED_GRID_CHILD_CLASSES = {"pv", "battery"}


# ---------------------------------------------------------------------------
# Legacy transform
# ---------------------------------------------------------------------------


def _get_nodes_for_fed(conf: DictConfig, fed_key: str) -> list[int]:
    """Resolve a legacy federate's placement, defaulting to every node in the grid."""
    num_nodes = int(conf.federates.grid.num_nodes)
    fed_cfg = conf.federates.get(fed_key)

    if fed_cfg is None:
        return list(range(num_nodes))

    placement = fed_cfg.get("placement", None)

    if placement is None:
        return list(range(num_nodes))

    return [int(x) for x in placement]


def _transform_legacy_config(extracted: ExtractedConfig) -> TransformedConfig:
    """Fill in the defaults and instance counts a legacy config leaves implicit."""
    conf: DictConfig = extracted.raw_config

    num_nodes = int(extracted.metadata["num_nodes"])

    for fed_key, fed_cfg in conf.federates.items():
        if "name" not in fed_cfg or not fed_cfg.name:
            fed_cfg.name = fed_key

        if "build_folder" not in fed_cfg or not fed_cfg.build_folder:
            fed_cfg.build_folder = f"federates/{fed_cfg.name}"

    conf.federates.grid.num_nodes = num_nodes

    for fed_key, fed_cfg in conf.federates.items():
        if fed_key in {"broker", "grid", "recorder"}:
            fed_cfg.num_instances = 1

        elif fed_key in {"house", "controller", "house_player"}:
            fed_cfg.num_instances = len(_get_nodes_for_fed(conf, fed_key))

        else:
            fed_cfg.num_instances = int(fed_cfg.get("num_instances", 1))

    total = 0

    for fed_key, fed_cfg in conf.federates.items():
        if fed_key == "broker":
            continue

        total += int(fed_cfg.get("num_instances", 1))

    conf.federates.broker.total_federates = int(total)

    print(f"Total federates excluding broker: {total}")

    OmegaConf.resolve(conf)

    return TransformedConfig(
        mode="legacy",
        conf=conf,
        output_path=extracted.output_path,
        data_input_path=extracted.data_input_path,
        config_path=str(extracted.config_path),
    )


# ---------------------------------------------------------------------------
# Tree/CST transform
# ---------------------------------------------------------------------------


def _clone_subtree_with_new_root(
    template: Tree,
    old_root_id: str,
    new_root_id: str,
    placement_bus: int,
) -> Tree:
    """Copy a federate subtree onto one bus, rewriting every id under a new root."""
    new_tree = Tree()
    id_map: dict[str, str] = {}

    for old_id in template.expand_tree(mode=Tree.DEPTH):
        if old_id == old_root_id:
            new_id = new_root_id
        elif old_id.startswith(old_root_id):
            new_id = old_id.replace(old_root_id, new_root_id, 1)
        else:
            new_id = f"{new_root_id}/{old_id}"

        id_map[old_id] = new_id

    for old_id in template.expand_tree(mode=Tree.DEPTH):
        old_node = template.get_node(old_id)
        new_id = id_map[old_id]

        parent_node = template.parent(old_id)
        new_parent = id_map[parent_node.identifier] if parent_node else None

        new_data = copy.deepcopy(old_node.data)

        if old_id == old_root_id:
            new_data["placement"] = placement_bus
            new_data["bus"] = placement_bus

        new_tree.create_node(
            tag=old_node.tag,
            identifier=new_id,
            parent=new_parent,
            data=new_data,
        )

    return new_tree


def expand_grid_nodes(tree: Tree, grid_nodes: dict[str, list[int] | None]) -> Tree:
    """Replicate each grid child onto the buses it is placed on.

    Dead code: `extract` sets every `grid_nodes` entry to `None`, so the loop below
    always skips. Placement is resolved on load indices in `load.py` - change it there.
    """
    for grid_id, buses in grid_nodes.items():
        if not tree.contains(grid_id):
            continue

        # Location-based grids are expanded later in load.py by using metadata.
        if buses is None:
            continue

        explicit_placements: dict[int, Tree] = {}
        fill_templates: list[Tree] = []

        children = list(tree.children(grid_id))

        for child in children:
            placement = child.data.get("placement")
            template_subtree = tree.remove_subtree(child.identifier)

            if isinstance(placement, int):
                placement = [placement]

            if isinstance(placement, list):
                for p in placement:
                    p = int(p)

                    if p in explicit_placements:
                        raise ValueError(
                            f"Bus {p} in grid '{grid_id}' is claimed by multiple federates."
                        )

                    if p not in buses:
                        raise ValueError(
                            f"Federate '{child.tag}' is placed on bus {p}, "
                            f"but this bus does not exist in grid '{grid_id}'."
                        )

                    explicit_placements[p] = template_subtree

            elif placement == "fill":
                fill_templates.append(template_subtree)

            else:
                raise ValueError(
                    f"Federate '{child.tag}' requires valid placement. "
                    f"Use an int, list[int], or 'fill'."
                )

        for bus in buses:
            new_root_id = f"{grid_id}/bus_{bus}"

            if bus in explicit_placements:
                template = explicit_placements[bus]

            elif fill_templates:
                template = fill_templates[0]

            else:
                tree.create_node(
                    tag=f"Empty Slot {bus}",
                    identifier=new_root_id,
                    parent=grid_id,
                    data={
                        "type": "empty",
                        "class": "empty",
                        "bus": bus,
                        "placement": bus,
                    },
                )
                continue

            subtree_to_paste = _clone_subtree_with_new_root(
                template=template,
                old_root_id=template.root,
                new_root_id=new_root_id,
                placement_bus=bus,
            )

            tree.paste(grid_id, subtree_to_paste)

    return tree


def add_pub_sub(node, topic: str, unit: str, kind: str = "publication") -> None:
    """Record one HELICS topic and its unit on a tree node."""
    key = "publications" if kind == "publication" else "subscriptions"

    if key not in node.data:
        node.data[key] = {}

    node.data[key][topic] = unit


def placement_shape_error(placement: Any) -> str | None:
    """Describe why `placement` is not an int, list[int] or 'fill', or None if it is.

    Shape only: whether the indices exist in the parent net is resolved in `load.py`,
    which is the first place that net is readable.
    """

    def is_index(value: Any) -> bool:
        # bool is an int subclass, and `placement: true` is a YAML typo, not index 1.
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0

    if placement == "fill" or is_index(placement):
        return None

    if isinstance(placement, list):
        if not placement:
            return "the list is empty"

        if not all(is_index(item) for item in placement):
            return "every list entry must be an int >= 0"

        if len(set(placement)) != len(placement):
            return "the list contains duplicate indices"

        return None

    return "use an int >= 0, a non-empty list of ints >= 0, or 'fill'"


def _grid_nesting_errors(tree: Tree, node) -> list[str]:
    """Net-independent checks on where a grid sits in the tree.

    A grid nested under a grid (an LV feeder on an MV net) attaches to the parent's
    loads, so it needs `placement` and, until auto-placement exists (issue #65), a
    `layout` - an InfDB location query returns an unknown number of feeders with no
    mapping onto the parent's loads.
    """
    data = node.data
    label = f"Node '{node.tag}' ({node.identifier})"
    placement = data.get("placement")
    is_root = tree.root == node.identifier

    if is_root:
        if placement is not None:
            return [
                f"[Grid] {label} is the root grid and has 'placement', but there is "
                f"no parent grid for it to attach to."
            ]
        return []

    parent_class = tree.parent(node.identifier).data.get("class")

    if parent_class != "grid":
        return [
            f"[Grid] {label} sits under a '{parent_class}' node. Grids can only be "
            f"nested under another grid; composegen only discovers grids whose "
            f"ancestors are all grids, so this one would never be wired."
        ]

    errors: list[str] = []

    if placement is None:
        errors.append(
            f"[Grid] {label} is nested under a grid and requires 'placement': the "
            f"parent grid's load index (an int), list of indices, or 'fill' that it "
            f"attaches to."
        )
    else:
        shape_error = placement_shape_error(placement)

        if shape_error:
            errors.append(
                f"[Grid] {label} has invalid placement {placement!r}: {shape_error}."
            )

    if data.get("location"):
        errors.append(
            f"[Grid] {label} is nested under a grid and uses 'location'. Nested "
            f"grids must use a 'layout' for now: an InfDB location query returns an "
            f"unknown number of LV feeders with no mapping onto the parent's loads "
            f"(auto-placement is a later phase, issue #65)."
        )

    return errors


def _house_controller_errors(tree: Tree, node) -> list[str]:
    """A hems or controller must sit directly under the house it drives.

    Only there does `load.py` wire it: it is renamed with its house's placed
    instance (`house_4.hems_0`) and given the scenario and house on its command
    line. Anywhere else it fell through to the generic wiring, which started
    the controller with a bare `--name` and it exited on its first line.
    """
    parent = tree.parent(node.identifier)
    parent_class = parent.data.get("class") if parent else None
    if parent_class == "house":
        return []

    where = f"sits under a '{parent_class}' node" if parent else "is the root"
    return [
        f"[HEMS] Node '{node.tag}' ({node.identifier}) {where}. A "
        f"{node.data.get('class')} drives one house and must be declared directly "
        f"under it."
    ]


def _grid_child_placement_errors(tree: Tree, node) -> list[str]:
    """Placement checks for a non-grid node that sits directly under a grid.

    These run here rather than where placement is resolved in `load.py`, so an
    unimplemented class is named before its missing placement is, and a
    duplicate index is refused before it can collapse two houses into one name
    or two load-player keys into one.
    """
    node_class = node.data.get("class")
    parent = tree.parent(node.identifier)
    if parent is None or parent.data.get("class") != "grid":
        return []

    label = f"Node '{node.tag}' ({node.identifier})"
    if node_class in UNIMPLEMENTED_GRID_CHILD_CLASSES:
        return [
            f"[Placement] {label} is a {node_class} placed directly in grid "
            f"'{parent.identifier}', but no standalone {node_class} federate "
            f"exists yet - its physics lives inside the house simulator. Declare "
            f"it as a sub-federate of a house instead."
        ]

    if node_class not in LOAD_PLACED_CLASSES:
        return []

    placement = node.data.get("placement")
    if placement is None:
        return [
            f"[Placement] {label} sits in grid '{parent.identifier}' and requires "
            f"'placement': the pandapower load index (an int), list of indices, "
            f"or 'fill' it is connected to."
        ]

    shape_error = placement_shape_error(placement)
    if shape_error:
        return [
            f"[Placement] {label} has invalid placement {placement!r}: {shape_error}."
        ]

    return []


# The three files an OCHRE Dwelling is built from, and the extensions each accepts.
# A `.csv` weather file is a Gridlock exogenous dataset (the house's `sample_data.csv`
# shape), which the federate converts to OCHRE's weather format; it carries no
# location, so those keys are required next to it. An `.epw` file carries its own.
OCHRE_HOUSE_FILE_FIELDS = {
    "hpxml": (".xml",),
    "schedule": (".csv",),
    "weather": (".epw", ".csv"),
}
OCHRE_HOUSE_CSV_WEATHER_LOCATION_FIELDS = ("latitude", "longitude", "timezone")
# Instead of an `hpxml` file, an ochre-house can give the R, C and volume of its
# building (as InfDB's ro-heat has them) and get an equivalent cube.
OCHRE_HOUSE_RC_REQUIRED = ("resistance_k_per_w", "capacitance_j_per_k", "volume_m3")
OCHRE_HOUSE_RC_OPTIONAL = ("heating_capacity_w", "setpoint_c")
# `capacity` / `power` of a battery, a number with a unit: "5 kWh", "2.5 kW", "800 W".
_QUANTITY = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*([A-Za-z]+)\s*$")
_ENERGY_TO_KWH = {"wh": 1e-3, "kwh": 1.0, "mwh": 1e3}
_POWER_TO_KW = {"w": 1e-3, "kw": 1.0, "mw": 1e3}


def parse_quantity(value: Any, units: dict[str, float]) -> float | None:
    """Convert a '<number> <unit>' string into the first unit's base (kWh or kW).

    Returns None for anything else, so the caller can name the field in its error.
    """
    match = _QUANTITY.match(str(value))
    if not match or isinstance(value, bool):
        return None
    factor = units.get(match.group(2).lower())
    return None if factor is None else float(match.group(1)) * factor


def battery_settings_from_node(data: dict) -> dict[str, float] | None:
    """A battery node's `capacity` and `power` as kWh and kW, None if unreadable."""
    capacity = parse_quantity(data.get("capacity"), _ENERGY_TO_KWH)
    power = parse_quantity(data.get("power"), _POWER_TO_KW)
    if not capacity or not power:
        return None
    return {"capacity_kwh": capacity, "max_power_kw": power}


def _battery_children(tree: Tree, node) -> list:
    return [
        child
        for child in tree.children(node.identifier)
        if child.data.get("class") == "battery"
    ]


# The strategies a building-hems can name and the numbers each needs. The federate has
# the same list (federates/building_hems/strategy.py); composegen only checks the shape,
# so a typo fails here and not in a container.
HEMS_STRATEGY_FIELDS = {"band": ("min_w", "max_w")}


def _validate_ochre_house_children(tree: Tree, node, where: str) -> list[str]:
    """An ochre-house is only the envelope: a battery belongs under a building-hems."""
    if _battery_children(tree, node):
        return [
            f"{where} has a battery sub-federate. A battery is a device of a "
            f"'{HEMS_BUILDING_CLASS}', which asks it for power; declare it there."
        ]
    return []


def _validate_building_hems(tree: Tree, node) -> list[str]:
    """A building-hems has one ochre-house and one battery, a known strategy, a bool."""
    where = f"[BuildingHems] Node '{node.tag}' ({node.identifier})"
    errors: list[str] = []

    classes = [child.data.get("class") for child in tree.children(node.identifier)]
    for needed in ("ochre-house", "battery"):
        if classes.count(needed) != 1:
            errors.append(
                f"{where} needs exactly one '{needed}' sub-federate, "
                f"has {classes.count(needed)}."
            )
    for other in sorted({c for c in classes if c not in ("ochre-house", "battery")}):
        errors.append(f"{where} has a '{other}' sub-federate; not supported yet.")

    strategy = node.data.get("strategy")
    name = strategy.get("name") if isinstance(strategy, dict) else None
    if name not in HEMS_STRATEGY_FIELDS:
        errors.append(
            f"{where} needs 'strategy' with a 'name', one of "
            f"{sorted(HEMS_STRATEGY_FIELDS)}; got {strategy!r}."
        )
    else:
        fields = HEMS_STRATEGY_FIELDS[name]
        values = [strategy.get(field) for field in fields]
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
            errors.append(
                f"{where}: strategy '{name}' needs numbers for {list(fields)}."
            )
        elif name == "band" and values[0] > values[1]:
            errors.append(f"{where}: strategy band has min_w above max_w.")
        unknown = sorted(set(strategy) - {"name", *fields})
        if unknown:
            errors.append(f"{where}: strategy '{name}' has unknown keys {unknown}.")

    iterate = node.data.get("iterate", True)
    if not isinstance(iterate, bool):
        errors.append(f"{where} has iterate '{iterate}'; expected true or false.")
    return errors


def _is_number(value: object) -> bool:
    """A real, finite number: not a bool, and not the .inf or .nan YAML can spell."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def rc_cube_from_config(rc: dict) -> RcCube:
    """The equivalent cube (`rc_cube.py`) for an `rc:` block that has been validated."""
    optional = {key: rc[key] for key in OCHRE_HOUSE_RC_OPTIONAL if key in rc}
    return rc_cube(
        rc["resistance_k_per_w"],
        rc["capacitance_j_per_k"],
        rc["volume_m3"],
        **optional,
    )


def _validate_ochre_house_rc(rc: Any, where: str) -> list[str]:
    """Check an `rc:` block: known keys, positive numbers, and a cube that can be built.

    Building the cube here makes an unreachable capacitance fail before anything is
    written, instead of when the house container starts.
    """
    if not isinstance(rc, dict):
        return [f"{where} has an 'rc' that is not a mapping of settings."]
    errors = []
    known = OCHRE_HOUSE_RC_REQUIRED + OCHRE_HOUSE_RC_OPTIONAL
    for key in sorted(set(rc) - set(known)):
        errors.append(
            f"{where} has an unknown rc setting '{key}'; known: {list(known)}."
        )
    for key in OCHRE_HOUSE_RC_REQUIRED:
        if key not in rc:
            errors.append(f"{where} has an 'rc' without '{key}'.")
    # `rc_cube` refuses these too, but on the first one; this lists them all at once.
    for key in OCHRE_HOUSE_RC_REQUIRED + ("heating_capacity_w",):
        if key in rc and not (_is_number(rc[key]) and rc[key] > 0):
            hint = (
                " YAML reads 3e7 as text: write 30000000 or 3.0e+7."
                if isinstance(rc[key], str)
                else ""
            )
            errors.append(
                f"{where} has rc {key} '{rc[key]}'; expected a positive number.{hint}"
            )
    if "setpoint_c" in rc and not _is_number(rc["setpoint_c"]):
        errors.append(
            f"{where} has rc setpoint_c '{rc['setpoint_c']}'; expected a number."
        )
    if errors:
        return errors
    try:
        rc_cube_from_config(rc)
    except RcCubeError as error:
        errors.append(f"{where} cannot build its rc house: {error}")
    return errors


def _validate_ochre_house_inputs(tree: Tree, node: Any, data: dict) -> list[str]:
    """Check an `ochre-house` node names its OCHRE inputs: three files, or `rc` for the house.

    Every file is required: a missing one would otherwise fall back to some default
    building or climate and run happily on data nobody chose.
    """
    errors: list[str] = []
    where = f"[OchreHouse] Node '{node.tag}' ({node.identifier})"

    uses_rc = "rc" in data
    if uses_rc and "hpxml" in data:
        errors.append(f"{where} has both 'hpxml' and 'rc'; use one of them.")
    if uses_rc:
        errors.extend(_validate_ochre_house_rc(data["rc"], where))

    for field, extensions in OCHRE_HOUSE_FILE_FIELDS.items():
        if uses_rc and field == "hpxml":
            continue
        value = data.get(field)
        if not value:
            hint = " (or 'rc')" if field == "hpxml" else ""
            errors.append(f"{where} requires '{field}'{hint}.")
        elif not str(value).lower().endswith(extensions):
            errors.append(
                f"{where} has {field} '{value}'; expected a file ending in "
                f"{' or '.join(extensions)}."
            )

    if str(data.get("weather", "")).lower().endswith(".csv"):
        for field in OCHRE_HOUSE_CSV_WEATHER_LOCATION_FIELDS:
            value = data.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(
                    f"{where} uses a CSV weather file, which has no location; "
                    f"'{field}' must be a number."
                )

    pv_capacity_kw = data.get("pv_capacity_kw")
    altitude = data.get("altitude")
    if (
        pv_capacity_kw is not None
        and str(data.get("weather", "")).lower().endswith(".csv")
        and (isinstance(altitude, bool) or not isinstance(altitude, (int, float)))
    ):
        errors.append(
            f"{where} has PV on a CSV weather file, which has no location; OCHRE's "
            f"PV model needs 'altitude' (metres) as a number."
        )
    if pv_capacity_kw is not None and (
        isinstance(pv_capacity_kw, bool)
        or not isinstance(pv_capacity_kw, (int, float))
        or pv_capacity_kw <= 0
    ):
        errors.append(
            f"{where} has pv_capacity_kw '{pv_capacity_kw}'; expected a positive "
            f"number (kW), or leave it out for a house without PV."
        )

    errors.extend(_validate_ochre_house_children(tree, node, where))

    return errors


def validate_tree(tree: Tree) -> None:
    """Report every missing or unsupported field at once, then refuse to run.

    Collected rather than raised one at a time so a misconfigured experiment is fixed in
    one pass instead of one container start per mistake.
    """
    validation_errors: list[str] = []

    for node in tree.all_nodes():
        data = node.data
        node_class = data.get("class")

        if not node_class:
            validation_errors.append(
                f"[Structure] Node '{node.tag}' ({node.identifier}) is missing 'class'."
            )
            continue

        if node_class not in SUPPORTED_TREE_CLASSES:
            validation_errors.append(
                f"[Structure] Node '{node.tag}' ({node.identifier}) has unsupported "
                f"class '{node_class}'. Supported classes: {sorted(SUPPORTED_TREE_CLASSES)}"
            )
            continue

        # A nested grid's placement is checked with its nesting rules below.
        if node_class != "grid":
            validation_errors.extend(_grid_child_placement_errors(tree, node))

        if node_class == "grid":
            layout = data.get("layout")
            location = data.get("location")

            if not layout and not location:
                validation_errors.append(
                    f"[Grid] Node '{node.tag}' ({node.identifier}) must specify "
                    f"either 'layout' or 'location'."
                )

            if layout and location:
                validation_errors.append(
                    f"[Grid] Node '{node.tag}' ({node.identifier}) specifies both "
                    f"'layout' and 'location'."
                )

            validation_errors.extend(_grid_nesting_errors(tree, node))

        elif node_class == "load":
            electrical_load = data.get("electrical_load")
            heat_load = data.get("heat_load")

            if not electrical_load and not heat_load:
                validation_errors.append(
                    f"[Load] Node '{node.tag}' ({node.identifier}) requires "
                    f"'electrical_load' or 'heat_load'."
                )

            elif not electrical_load:
                validation_errors.append(
                    f"[Load] Node '{node.tag}' ({node.identifier}) defines only "
                    f"'heat_load'. Heat loads are not implemented yet; give it "
                    f"an 'electrical_load' CSV."
                )

            elif not str(electrical_load).endswith(".csv"):
                validation_errors.append(
                    f"[Load] Node '{node.tag}' ({node.identifier}) requests "
                    f"electrical_load '{electrical_load}'. Standard load "
                    f"profiles are not implemented yet; give it a CSV file in "
                    f"the data input directory."
                )

        elif node_class == "house":
            if not data.get("model"):
                validation_errors.append(
                    f"[House] Node '{node.tag}' ({node.identifier}) requires 'model'."
                )

            if not data.get("exogenous_data"):
                validation_errors.append(
                    f"[House] Node '{node.tag}' ({node.identifier}) requires "
                    f"'exogenous_data'."
                )

        elif node_class == "ochre-house":
            validation_errors.extend(_validate_ochre_house_inputs(tree, node, data))

        elif node_class == HEMS_BUILDING_CLASS:
            validation_errors.extend(_validate_building_hems(tree, node))

        elif node_class == "pv":
            if not data.get("max_production"):
                validation_errors.append(
                    f"[PV] Node '{node.tag}' ({node.identifier}) requires "
                    f"'max_production'."
                )

            if not data.get("capacity"):
                validation_errors.append(
                    f"[PV] Node '{node.tag}' ({node.identifier}) requires 'capacity'."
                )

        elif node_class == "battery":
            for field, units in (("capacity", _ENERGY_TO_KWH), ("power", _POWER_TO_KW)):
                value = data.get(field)
                if not value:
                    validation_errors.append(
                        f"[Battery] Node '{node.tag}' ({node.identifier}) requires "
                        f"'{field}'."
                    )
                elif not parse_quantity(value, units):
                    validation_errors.append(
                        f"[Battery] Node '{node.tag}' ({node.identifier}) has "
                        f"{field} '{value}'; expected a positive number with a unit, "
                        f'one of {sorted(units)} (e.g. "5 kWh" or "2 kW").'
                    )

        elif node_class in HOUSE_CONTROLLER_CLASSES:
            if not data.get("control_strategy"):
                validation_errors.append(
                    f"[HEMS] Node '{node.tag}' ({node.identifier}) requires "
                    f"'control_strategy'."
                )

            validation_errors.extend(_house_controller_errors(tree, node))

    if validation_errors:
        print("Configuration invalid:")

        for error in validation_errors:
            print(f" - {error}")

        raise ValueError("Configuration validation failed.")


def _forecast_margin_seconds(tree: Tree, node, time_step: float) -> float:
    """Extra coverage a house needs beyond the run itself, in seconds.

    A house controlled by a HEMS is read past the end of the run: at the last
    simulation step the MPC still asks for a full window of forecast. Without
    the margin the solver is handed a short window, which it cannot use - so
    the requirement belongs here, before anything starts, rather than being
    papered over at runtime.
    """
    if node.data.get("class") != "house":
        return 0.0

    has_controller = any(
        child.data.get("class") in HOUSE_CONTROLLER_CLASSES
        for child in tree.children(node.identifier)
    )

    return MPC_FORECAST_HORIZON_STEPS * time_step if has_controller else 0.0


def validate_timeseries_coverage(
    tree: Tree, general_cfg: dict, data_input_path: Path
) -> None:
    """Ensure every timeseries CSV covers everything that will be read from it.

    Without this, a load-player federate silently holds its last known
    value once the CSV runs out, producing a flat/stale load for the
    remainder of the run instead of failing.

    A CSV longer than needed is fine and stays untouched: federates index into
    it by simulation step, so the run simply stops before the surplus.

    Expects ``general_cfg`` as ``process_general_config`` returns it: the run
    length is its resolved ``duration``, whatever form the times were given in.
    """
    duration = float(general_cfg["duration"])
    start_time = general_cfg["start_time"]
    end_time = general_cfg["end_time"]
    time_step = float(general_cfg["time_step"])
    validation_errors: list[str] = []

    fields_by_class = {
        "load": ("electrical_load", "heat_load"),
        "house": ("exogenous_data",),
        "ochre-house": ("weather",),
    }

    for node in tree.all_nodes():
        data = node.data
        fields = fields_by_class.get(data.get("class"))
        if not fields:
            continue

        margin = _forecast_margin_seconds(tree, node, time_step)
        required = duration + margin

        for field in fields:
            csv_name = data.get(field)
            if not csv_name or not str(csv_name).endswith(".csv"):
                continue

            csv_path = data_input_path / csv_name
            if not csv_path.exists():
                validation_errors.append(
                    f"[Timeseries] Node '{node.tag}' ({node.identifier}): "
                    f"'{field}' file '{csv_path}' not found."
                )
                continue

            timestamps = pd.read_csv(csv_path, usecols=["timestamp"])["timestamp"]

            if timestamps.dtype == object:
                timestamps = pd.to_datetime(timestamps).astype("int64") // 10**9

            first_ts = float(timestamps.min())
            if first_ts > 1_000_000:
                timestamps = timestamps - first_ts

            covered = float(timestamps.max())

            if covered < required:
                because = (
                    f"the experiment runs for {duration:.0f}s "
                    f"(start_time={start_time}, end_time={end_time})"
                )

                if margin:
                    because += (
                        f" and its HEMS needs a further {margin:.0f}s "
                        f"({MPC_FORECAST_HORIZON_STEPS} steps of "
                        f"{time_step:.0f}s) of forecast at the last step"
                    )

                validation_errors.append(
                    f"[Timeseries] Node '{node.tag}' ({node.identifier}): "
                    f"'{field}' file '{csv_name}' only covers {covered:.0f}s "
                    f"but {required:.0f}s are needed - {because}. Provide a "
                    f"longer timeseries or shorten the experiment duration."
                )

    if validation_errors:
        print("Timeseries coverage invalid:")

        for error in validation_errors:
            print(f" - {error}")

        raise ValueError("Timeseries coverage validation failed.")


def process_general_config(general_cfg: dict) -> dict:
    """Normalise the `general:` block to ISO timestamps and an integer time step.

    ``start_time`` / ``end_time`` / ``duration`` are resolved by
    ``run_window.resolve_run_window`` (any two fix the third; all three are
    refused); afterwards all three are set, the times as ISO wall clock and
    ``duration`` in seconds.
    """
    window = resolve_run_window(general_cfg)
    general_cfg["start_time"] = window.start_iso
    general_cfg["end_time"] = window.end_iso
    general_cfg["duration"] = window.duration_s

    if "time_step" not in general_cfg or general_cfg["time_step"] is None:
        general_cfg["time_step"] = 1

    # CST's HelicsMsg.verify type-checks every value against its default with
    # exact type equality, and `period` defaults to the int 1. A float here -
    # including the old 1.0 default used when time_step was omitted - fails
    # deep inside composegen with "Diction type '<class 'float'>' not allowed
    # for period". Whole-number floats are accepted and narrowed; genuinely
    # fractional ones are unsupported, so say so here rather than there.
    time_step = general_cfg["time_step"]

    if isinstance(time_step, float) and time_step.is_integer():
        general_cfg["time_step"] = int(time_step)

    elif not isinstance(time_step, int):
        raise ValueError(
            f"[General] 'time_step' must be a whole number of seconds, got "
            f"{time_step!r}. HELICS periods are configured as integers here, "
            f"so sub-second time steps are not supported."
        )

    return general_cfg


def wire_pub_sub(tree: Tree) -> None:
    """Derive every HELICS topic from the parent/child pairs in the tree.

    Topics are named after the child's node id, which is why a federate discovers
    its keys from the CST config at startup instead of building them by name.
    """
    for node in tree.all_nodes():
        node.data.pop("publications", None)
        node.data.pop("subscriptions", None)

    for parent_node in tree.all_nodes():
        parent_class = parent_node.data.get("class")
        children = tree.children(parent_node.identifier)

        for child_node in children:
            child_class = child_node.data.get("class")

            if parent_class == "grid":
                voltage_topic = f"{child_node.identifier}/voltage"

                add_pub_sub(parent_node, voltage_topic, "pu", "publication")
                add_pub_sub(child_node, voltage_topic, "pu", "subscription")

                if child_class in [*BUILDING_CLASSES, "load", "battery", "pv", "grid"]:
                    p_topic = f"{child_node.identifier}/active_power"
                    q_topic = f"{child_node.identifier}/reactive_power"

                    add_pub_sub(parent_node, p_topic, "W", "subscription")
                    add_pub_sub(parent_node, q_topic, "VAr", "subscription")

                    add_pub_sub(child_node, p_topic, "W", "publication")
                    add_pub_sub(child_node, q_topic, "VAr", "publication")

                if child_class in [*BUILDING_CLASSES, "hems", "controller"]:
                    control_topic = f"{child_node.identifier}/control"

                    add_pub_sub(parent_node, control_topic, "json", "publication")
                    add_pub_sub(child_node, control_topic, "json", "subscription")

            elif parent_class == "house":
                if child_class in ["pv", "battery", "hems", "controller"]:
                    p_topic = f"{child_node.identifier}/active_power"
                    q_topic = f"{child_node.identifier}/reactive_power"
                    v_topic = f"{child_node.identifier}/voltage"

                    add_pub_sub(parent_node, p_topic, "W", "subscription")
                    add_pub_sub(parent_node, q_topic, "VAr", "subscription")
                    add_pub_sub(parent_node, v_topic, "pu", "subscription")

                    add_pub_sub(child_node, p_topic, "W", "publication")
                    add_pub_sub(child_node, q_topic, "VAr", "publication")
                    add_pub_sub(child_node, v_topic, "pu", "publication")

                    control_topic = f"{child_node.identifier}/control"

                    add_pub_sub(parent_node, control_topic, "json", "publication")
                    add_pub_sub(child_node, control_topic, "json", "subscription")


def _transform_tree_config(extracted: ExtractedConfig) -> TransformedConfig:
    """Validate a tree config, normalise its `general:` block, and wire its topics."""
    if extracted.tree is None:
        raise ValueError("Tree config expected, but extracted.tree is None.")

    tree = extracted.tree

    validate_tree(tree)
    expand_grid_nodes(tree, extracted.grid_nodes)

    general_cfg = process_general_config(extracted.raw_config.get("general", {}))
    validate_timeseries_coverage(tree, general_cfg, extracted.data_input_path)

    wire_pub_sub(tree)

    return TransformedConfig(
        mode="tree",
        tree=tree,
        general_cfg=general_cfg,
        output_path=extracted.output_path,
        data_input_path=extracted.data_input_path,
        config_path=str(extracted.config_path),
    )


# ---------------------------------------------------------------------------
# Run metadata generation
# ---------------------------------------------------------------------------


def get_git_commit() -> str:
    """Get git commit hash from environment variable."""
    return os.getenv("GIT_COMMIT", "unknown")


def generate_run_metadata(experiment_path: str, general_cfg: dict) -> dict:
    """Generate metadata for this run."""
    now = datetime.now()
    timestamp_iso = now.strftime("%Y%m%d_%H%M%S")
    timestamp_unix = int(now.timestamp())

    # Read full experiment file as raw YAML string
    with open(experiment_path, "r") as f:
        experiment_yaml_raw = f.read()

    analysis_name = general_cfg.get("name", "GridLock")
    scenario_name = f"{analysis_name}_{timestamp_iso}"

    return {
        "timestamp_iso": timestamp_iso,
        "timestamp_unix": timestamp_unix,
        "scenario_name": scenario_name,
        "analysis": analysis_name,
        "git_commit": get_git_commit(),
        "experiment_path": experiment_path,
        "experiment_yaml_raw": experiment_yaml_raw,
    }


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def transform(extracted: ExtractedConfig) -> TransformedConfig:
    """Dispatch to the tree or legacy transform for an extracted config."""
    if extracted.mode == "legacy":
        return _transform_legacy_config(extracted)

    if extracted.mode == "tree":
        return _transform_tree_config(extracted)

    raise ValueError(f"Unsupported config mode: {extracted.mode}")
