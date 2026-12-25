"""The experiment file: from YAML to a checked tree of nodes.

Everything that can be told without looking into a net is checked here; what depends
on the loads of a net follows in `planning`.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gridlock.clock import Clock, read_clock
from gridlock.errors import Problems
from gridlock.machines.config import MachinesConfig, read_machines
from gridlock.manifests import (
    SOURCE_KEYS,
    Condition,
    Field,
    Manifest,
    existing_file,
    existing_folder,
)
from gridlock.series import InfdbSeries, SeriesSource, align_series, parse_series
from gridlock.strict_yaml import read_yaml
from gridlock.units import is_number, parse_duration, parse_quantity

FILL = "fill"
FILES = "files"
SITE = "site"
"""How a controller calls the site it belongs to, so no child may use the name."""

NET_SUFFIXES = (".json", ".xlsx")
_NAME = re.compile(r"[A-Za-z0-9_-]+")
_TOP_KEYS = {
    *("name", "start", "duration", "end", "step", "data"),
    *("convergence", "processes", "machines", "federation"),
}
_NODE_KEYS = {"id", "type", "config", "placement", "children"}
_QUERY_KEYS = {"plz", "kcid", "bcid", "version"}


@dataclass(frozen=True)
class Convergence:
    """When a step counts as settled."""

    max_rounds: int = 60
    power_tolerance_w: float = 0.1
    voltage_tolerance: float = 1e-6


@dataclass(frozen=True)
class Source:
    """Where a grid node says its net comes from: one of `SOURCE_KEYS`."""

    kind: str
    value: Any


@dataclass(frozen=True)
class InfdbValue:
    """A quantity taken from InfDB for the load an instance sits on."""

    spec: Field
    household_wh: float | None = None
    """Annual energy of a household, where the one stored in InfDB is not wanted."""


@dataclass
class Node:
    """An entry of the experiment tree."""

    path: str
    id: str
    manifest: Manifest
    parent: "Node | None" = None
    placement: str | tuple[int, ...] | None = None
    source: Source | None = None
    config: dict[str, Any] = field(default_factory=dict)
    series: dict[str, SeriesSource | InfdbSeries] = field(default_factory=dict)
    infdb_values: dict[str, InfdbValue] = field(default_factory=dict)
    forecast_steps: int = 0
    children: list["Node"] = field(default_factory=list)

    @property
    def role(self) -> str:
        """Return the role of the node's simulator."""
        return self.manifest.role

    @property
    def controls(self) -> Sequence[str]:
        """Return the ids of the siblings a controller controls."""
        key = self.manifest.siblings_field
        return (self.config[key] or ()) if key else ()

    @property
    def grid(self) -> "Node | None":
        """Return the grid this node is connected to; None for the root."""
        node = self.parent
        while node and node.role != "grid":
            node = node.parent
        return node

    def walk(self) -> Iterator["Node"]:
        """Yield this node and everything below it."""
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True)
class Experiment:
    """A checked experiment."""

    path: Path
    name: str
    clock: Clock
    convergence: Convergence
    processes: Mapping[str, int]
    machines: MachinesConfig
    root: Node

    def manifests(self) -> dict[str, Manifest]:
        """Return the simulators this experiment needs, by type."""
        return {n.manifest.type: n.manifest for n in self.root.walk()}


def load_experiment(
    path: Path, manifests: Mapping[str, Manifest], default_data: Path
) -> Experiment:
    """Read and check an experiment, raising one error that names every problem."""
    raw = read_yaml(path)
    problems = Problems()
    for key in sorted(map(str, raw.keys() - _TOP_KEYS)):
        problems.add(key, "unknown key")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        problems.add("name", f"'{name}' must consist of letters, digits, _ and -")
    clock = read_clock(raw, problems)
    convergence = _read_convergence(raw.get("convergence", {}), problems)
    data = default_data
    if "data" in raw:
        try:
            data = existing_folder(raw["data"], path.parent)
        except ValueError as error:
            problems.add("data", error)
    # Without a clock the rest can still be checked, except for what needs times.
    reader = _TreeReader(manifests, clock, data, problems)
    root = reader.read(raw.get("federation"), None, 0)
    if root and root.role != "grid":
        problems.add(root.path, f"the top node must be a grid, not a {root.role}")
    processes = _read_processes(raw.get("processes", {}), root, problems)
    machines = read_machines(raw.get("machines"), problems)
    if root and clock:
        _check_series(root, clock, problems)
        _check_infdb_use(root, problems)
    problems.raise_if_any()
    assert isinstance(name, str) and clock and root
    return Experiment(
        path.resolve(), name, clock, convergence, processes, machines, root
    )


def _read_convergence(raw: object, problems: Problems) -> Convergence:
    if not isinstance(raw, dict):
        problems.add("convergence", "must be a mapping")
        return Convergence()
    values: dict[str, Any] = {}
    for key, value in raw.items():
        where = f"convergence.{key}"
        if key == "max_rounds":
            if isinstance(value, int) and not isinstance(value, bool) and value > 1:
                values[key] = value
            else:
                problems.add(where, "must be a whole number above 1")
        elif key == "power_tolerance":
            try:
                values["power_tolerance_w"] = parse_quantity(value, "W")
            except ValueError as error:
                problems.add(where, error)
        elif key == "voltage_tolerance":
            if is_number(value):
                values[key] = float(value)
            else:
                problems.add(where, "must be a number (per unit)")
        else:
            problems.add(where, "unknown key")
    if any(value < 0 for value in values.values()):
        problems.add("convergence", "a tolerance cannot be negative")
    return Convergence(**values)


def _read_processes(
    raw: object, root: Node | None, problems: Problems
) -> dict[str, int]:
    if not isinstance(raw, dict):
        problems.add("processes", "must map a simulator type to a number")
        return {}
    used = {n.manifest.type for n in root.walk()} if root else set(raw)
    for type_, count in raw.items():
        if type_ not in used:
            problems.add(f"processes.{type_}", "no node of this type in the experiment")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            problems.add(f"processes.{type_}", "must be a whole number from 1")
    return raw


class _TreeReader:
    """Reads nodes and checks each against its manifest and its neighbours."""

    def __init__(
        self,
        manifests: Mapping[str, Manifest],
        clock: Clock | None,
        data: Path,
        problems: Problems,
    ) -> None:
        self._manifests = manifests
        self._clock = clock
        self._data = data
        self._problems = problems

    def read(self, raw: object, parent: Node | None, index: int) -> Node | None:
        """Read one node with its children; None if it is too broken to use."""
        above = f"{parent.path}/" if parent else ""
        if not isinstance(raw, dict):
            where = f"{above}children[{index}]" if parent else "federation"
            self._problems.add(where, "must be a node with id and type")
            return None
        id_ = raw.get("id")
        path = f"{above}{id_ if id_ is not None else f'children[{index}]'}"
        if not isinstance(id_, str) or not _NAME.fullmatch(id_):
            self._problems.add(path, "'id' must consist of letters, digits, _ and -")
            id_ = str(id_)
        for key in sorted(map(str, raw.keys() - _NODE_KEYS)):
            self._problems.add(path, f"unknown key '{key}'")
        type_ = raw.get("type")
        if not isinstance(type_, str) or type_ not in self._manifests:
            known = ", ".join(sorted(self._manifests))
            self._problems.add(path, f"unknown type '{type_}'; there are: {known}")
            return None
        node = Node(path, id_, self._manifests[type_], parent)
        self._check_position(node)
        node.placement = self._read_placement(node, raw)
        config = raw.get("config", {})
        if not isinstance(config, dict):
            self._problems.add(path, "'config' must be a mapping")
            config = {}
        self._read_config(node, config)
        children = raw.get("children", [])
        if not isinstance(children, list):
            self._problems.add(path, "'children' must be a list")
            children = []
        read = [self.read(child, node, i) for i, child in enumerate(children)]
        node.children = [child for child in read if child]
        self._check_children(node, complete=len(node.children) == len(read))
        return node

    def _check_position(self, node: Node) -> None:
        parent = node.parent
        if parent is None:
            return
        if parent.role == "grid":
            if node.role == "controller":
                self._problems.add(node.path, "a controller must be a child of a site")
            return
        if node.id == SITE:
            self._problems.add(node.path, f"the id '{SITE}' is reserved")
        if node.role == "grid":
            self._problems.add(node.path, "a grid must be a child of a grid")

    def _read_placement(
        self, node: Node, raw: Mapping[str, Any]
    ) -> str | tuple[int, ...] | None:
        on_grid = node.parent is not None and node.parent.role == "grid"
        if not on_grid or node.role == "controller":
            if "placement" in raw:
                self._problems.add(node.path, "only a child of a grid has a placement")
            return None
        if "placement" not in raw:
            self._problems.add(
                node.path, "needs a 'placement': a load index, a list, fill or files"
            )
            return None
        value = raw["placement"]
        if value == FILL or (value == FILES and node.role == "grid"):
            return value
        if value == FILES:
            self._problems.add(node.path, "placement 'files' is only for grids")
            return None
        loads = value if isinstance(value, list) else [value]
        if not loads or any(
            not isinstance(i, int) or isinstance(i, bool) or i < 0 for i in loads
        ):
            self._problems.add(
                node.path,
                f"placement '{value}' is not a load index, a list of them, "
                "fill or files",
            )
            return None
        repeated = sorted({i for i in loads if loads.count(i) > 1})
        if repeated:
            self._problems.add(node.path, f"placement names load {repeated} twice")
        return tuple(loads)

    def _read_config(self, node: Node, raw: dict[str, Any]) -> None:
        fields = node.manifest.config
        given = dict(raw)
        if node.role == "grid":
            node.source = self._read_source(node, given)
        for key in sorted(map(str, given.keys() - fields.keys())):
            known = ", ".join([*SOURCE_KEYS] * (node.role == "grid") + [*fields])
            self._problems.add(node.path, f"config.{key}: unknown key; known: {known}")
        horizon = node.manifest.horizon_field
        for key in fields:
            if key != horizon:
                self._read_key(node, key, given)
        chosen = node.manifest.chosen(node.config)
        if horizon and any(condition.one_step for condition in chosen.values()):
            if horizon in given:
                self._check_unused_horizon(node, given[horizon])
            node.config[horizon] = 1
        elif horizon:
            self._read_key(node, horizon, given)
        self._check_condition(node, "", Condition(one_of=node.manifest.one_of), given)
        for key, others in node.manifest.requires.items():
            if key in given:
                self._check_condition(node, f".{key}", Condition(others), given)
        for choice, condition in chosen.items():
            self._check_condition(node, f".{choice}", condition, given)
        self._check_order(node)

    def _read_key(self, node: Node, key: str, given: Mapping[str, Any]) -> None:
        spec = node.manifest.config[key]
        if spec.kind != "series":
            node.config[key] = None
        if key in given:
            self._read_field(node, key, spec, given[key])
        elif spec.required:
            self._problems.add(node.path, f"config.{key}: missing")
        elif spec.default is not None and spec.kind == "horizon":
            self._read_field(node, key, spec, spec.default)
        elif spec.default is not None:
            node.config[key] = spec.default

    def _check_condition(
        self, node: Node, whose: str, condition: Condition, given: Mapping[str, Any]
    ) -> None:
        missing = [key for key in condition.requires if key not in given]
        if missing:
            self._problems.add(
                node.path, f"config{whose}: also needs {', '.join(missing)}"
            )
        for group in condition.one_of:
            count = sum(key in given for key in group)
            if count != 1:
                self._problems.add(
                    node.path,
                    f"config{whose}: give exactly one of {', '.join(group)}; "
                    f"{count} are given",
                )

    def _check_unused_horizon(self, node: Node, value: object) -> None:
        """Refuse a typing error, but not a length that does not fit the step."""
        try:
            parse_duration(value)
        except ValueError as error:
            horizon = node.manifest.horizon_field
            self._problems.add(node.path, f"config.{horizon}: {error}")

    def _check_order(self, node: Node) -> None:
        for keys in node.manifest.order:
            # A key without a value is optional, or its own problem is listed already.
            known = {k: node.config[k] for k in keys if node.config[k] is not None}
            if [*known.values()] != sorted(known.values()):
                values = ", ".join(f"{key} {value:g}" for key, value in known.items())
                self._problems.add(
                    node.path, f"config: needs {' <= '.join(known)}, but has {values}"
                )

    def _read_field(self, node: Node, key: str, spec: Field, value: object) -> None:
        try:
            if spec.kind == "series":
                node.series[key] = parse_series(value, spec, self._data)
            elif spec.infdb and value == "infdb":
                node.infdb_values[key] = InfdbValue(spec)
            elif spec.infdb and isinstance(value, dict):
                node.infdb_values[key] = _read_infdb_value(value, spec)
            elif self._clock or spec.kind != "horizon":
                node.config[key] = spec.parse(value, self._clock, self._data)  # type: ignore[arg-type]
        except ValueError as error:
            self._problems.add(node.path, f"config.{key}: {error}")

    def _read_source(self, node: Node, config: dict[str, Any]) -> Source | None:
        """Take the source keys out of a grid's config."""
        given = {key: config.pop(key) for key in SOURCE_KEYS if key in config}
        if node.placement == FILES:
            if given.keys() - {"folder"}:
                self._problems.add(
                    node.path, "placement 'files' takes no source but 'folder'"
                )
            elif not given and not self._has_file_source(node.parent):
                self._problems.add(
                    node.path,
                    "placement 'files' needs config.folder, "
                    "because the parent grid does not come from a file",
                )
            folder = given.get("folder")
            if folder is None:
                return Source("folder", None)
            try:
                return Source("folder", existing_folder(folder, self._data))
            except ValueError as error:
                self._problems.add(node.path, error)
                return None
        if "folder" in given:
            self._problems.add(
                node.path, "config.folder: only valid with placement 'files'"
            )
        sources = [key for key in given if key != "folder"]
        if len(sources) != 1:
            self._problems.add(
                node.path,
                "config: a grid needs exactly one of file, network, infdb; "
                f"{len(sources)} are given",
            )
            return None
        kind = sources[0]
        try:
            return Source(kind, self._read_source_value(kind, given[kind]))
        except ValueError as error:
            self._problems.add(node.path, f"config.{kind}: {error}")
            return None

    @staticmethod
    def _has_file_source(parent: Node | None) -> bool:
        source = parent.source if parent else None
        # A parent whose own source is broken is reported there.
        return source is None or source.kind in ("file", "folder")

    def _read_source_value(self, kind: str, value: object) -> object:
        if kind == "file":
            path = existing_file(value, self._data)
            if path.suffix not in NET_SUFFIXES:
                raise ValueError(f"{path.name} is neither .json nor .xlsx")
            return path
        if kind == "network":
            if not isinstance(value, str):
                raise ValueError(f"'{value}' is not a name in pandapower.networks")
            return value
        return _read_queries(value)

    def _check_children(self, node: Node, complete: bool) -> None:
        """Check the rules between siblings; `complete` says none was unreadable."""
        children = node.children
        if not children:
            return
        if node.role == "controller" or (
            node.role == "device" and not node.manifest.accepts_children
        ):
            self._problems.add(
                node.path, f"type '{node.manifest.type}' cannot have children"
            )
        ids = [child.id for child in children]
        for id_ in sorted({i for i in ids if ids.count(i) > 1}):
            self._problems.add(node.path, f"two children have the id '{id_}'")
        if sum(child.placement == FILL for child in children) > 1:
            self._problems.add(node.path, "only one child can have placement 'fill'")
        if node.role != "device":
            return
        devices = {c.id: c for c in children if c.role == "device"}
        controllers = [c for c in children if c.role == "controller"]
        controlled: dict[str, str] = {}
        for controller in controllers:
            for id_ in controller.controls:
                if id_ not in devices:
                    if complete:
                        self._problems.add(
                            controller.path, f"controls '{id_}', no device beside it"
                        )
                elif not devices[id_].manifest.controllable:
                    self._problems.add(
                        controller.path,
                        f"controls '{id_}', but type "
                        f"'{devices[id_].manifest.type}' is not controllable",
                    )
                elif id_ in controlled:
                    self._problems.add(
                        controller.path,
                        f"controls '{id_}', which '{controlled[id_]}' controls already",
                    )
                controlled.setdefault(str(id_), controller.id)
        if controllers:
            for device in devices.values():
                if device.children:
                    # Its plan would miss their power, without any sign of it.
                    self._problems.add(
                        device.path,
                        "has nodes below it, which the controller "
                        f"'{controllers[0].id}' cannot see; put them beside it",
                    )
        horizons = [
            c.config.get(c.manifest.horizon_field) or 0
            for c in controllers
            if c.manifest.horizon_field
        ]
        longest = max(horizons, default=0)
        for member in (node, *children):
            member.forecast_steps = max(member.forecast_steps, longest)


def _read_infdb_value(value: Mapping[Any, Any], spec: Field) -> InfdbValue:
    options = value.get("infdb")
    if len(value) != 1 or not isinstance(options, dict) or [*options] != ["household"]:
        raise ValueError(
            "must be a quantity, infdb, or {infdb: {household: <energy a year>}}"
        )
    return InfdbValue(spec, parse_quantity(options["household"], "Wh"))


def _read_queries(value: object) -> tuple[Any, ...]:
    """Read `{plz, kcid, bcid, version}` or a list of them."""
    # Imported on use: only experiments with an InfDB source need the database client.
    from gridlock.infdb import GridQuery

    entries = value if isinstance(value, list) else [value]
    if not entries:
        raise ValueError("the list is empty")
    queries = []
    for entry in entries:
        if not isinstance(entry, dict) or "plz" not in entry:
            raise ValueError(f"'{entry}' is not a mapping with plz, kcid, bcid")
        unknown = entry.keys() - _QUERY_KEYS
        if unknown:
            raise ValueError(f"unknown key(s) {', '.join(sorted(map(str, unknown)))}")
        numbers = {}
        for key in ("plz", "kcid", "bcid"):
            if key not in entry:
                continue
            try:
                numbers[key] = int(str(entry[key]))
            except ValueError:
                raise ValueError(f"{key} '{entry[key]}' is not a number") from None
        version = entry.get("version")
        if version is not None and type(version) not in (str, int):
            raise ValueError(
                f"version {version} must be in quotes, because 1.10 is read as 1.1"
            )
        queries.append(
            GridQuery(**numbers, version=None if version is None else str(version))
        )
    return tuple(queries)


def _check_series(root: Node, clock: Clock, problems: Problems) -> None:
    """Align every CSV once, so that a gap shows before any grid is touched."""
    for node in root.walk():
        for key, source in node.series.items():
            if isinstance(source, SeriesSource):
                spec = node.manifest.config[key]
                try:
                    align_series(source, spec, clock, node.forecast_steps)
                except ValueError as error:
                    problems.add(node.path, f"config.{key}: {error}")


def _check_infdb_use(root: Node, problems: Problems) -> None:
    """Refuse InfDB values on a grid whose loads InfDB does not know."""
    for node in root.walk():
        wanted = [*node.infdb_values]
        wanted += [k for k, s in node.series.items() if isinstance(s, InfdbSeries)]
        source = node.grid.source if node.grid else None
        if source and source.kind != "infdb":
            for key in wanted:
                problems.add(
                    node.path,
                    f"config.{key}: comes from InfDB, so its grid must too; "
                    f"it comes from '{source.kind}'",
                )
