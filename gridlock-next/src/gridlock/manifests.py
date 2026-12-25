"""Simulators as the core sees them: the folder's `simulator.yaml`, nothing else."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pint

from gridlock.clock import Clock
from gridlock.errors import ExperimentError, Problems
from gridlock.strict_yaml import read_yaml
from gridlock.units import (
    conversion_factor,
    is_number,
    parse_duration,
    parse_quantity,
    units,
)

MANIFEST = "simulator.yaml"
ROLES = ("grid", "device", "controller")
SOURCE_KEYS = ("file", "network", "infdb", "folder")
"""Config keys of a grid that say where its net comes from; they belong to the core."""
INFDB_UNITS = {"annual_electricity": "Wh"}
"""What InfDB knows about a load besides its time series, and in which unit."""

_KIND_KEYS: dict[str, set[str]] = {
    "quantity": {"unit", "min", "max", "infdb"},
    "number": {"min", "max"},
    "integer": {"min", "max"},
    "boolean": set(),
    "string": set(),
    "choice": {"choices"},
    "duration": set(),
    "horizon": set(),
    "file": set(),
    "series": {"columns"},
    "siblings": set(),
    "mapping": set(),
}
_DEVICE_FLAGS = ("accepts_children", "observable", "controllable", "reads_voltage")
_MANIFEST_KEYS = {
    *("type", "summary", "engine", "role", "model", "prepare", "config"),
    *("one_of", "requires", *_DEVICE_FLAGS),
}


@dataclass(frozen=True)
class Column:
    """A column a series field offers to the model."""

    unit: str
    required: bool = False
    default: float | None = None


@dataclass(frozen=True)
class Field:
    """One config key of a simulator."""

    kind: str
    required: bool = False
    default: Any = None
    help: str = ""
    unit: str = "dimensionless"
    min: float | None = None
    max: float | None = None
    infdb: str | None = None
    choices: tuple[str, ...] = ()
    columns: Mapping[str, Column] = field(default_factory=dict)

    def parse(self, value: object, clock: Clock, data: Path) -> Any:  # noqa: ANN401
        """Return an experiment's value the way the model wants it."""
        if value is None:
            raise ValueError("is empty")
        return getattr(self, f"_parse_{self.kind}")(value, clock, data)

    def check_limits(self, value: float) -> float:
        """Return the value if it is within `min` and `max`."""
        unit = "" if self.unit == "dimensionless" else f" {self.unit}"
        if self.min is not None and value < self.min:
            raise ValueError(f"{value:g}{unit} is below the minimum {self.min:g}{unit}")
        if self.max is not None and value > self.max:
            raise ValueError(f"{value:g}{unit} is above the maximum {self.max:g}{unit}")
        return value

    def _parse_quantity(self, value: object, *_: object) -> float:
        return self.check_limits(parse_quantity(value, self.unit))

    def _parse_number(self, value: object, *_: object) -> float:
        if not is_number(value):
            raise ValueError(f"'{value}' is not a number")
        return self.check_limits(float(value))  # type: ignore[arg-type]

    def _parse_integer(self, value: object, *_: object) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"'{value}' is not a whole number")
        self.check_limits(value)
        return value

    def _parse_boolean(self, value: object, *_: object) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"'{value}' is not true or false")
        return value

    def _parse_string(self, value: object, *_: object) -> str:
        if not isinstance(value, str):
            raise ValueError(f"'{value}' is not text; put it in quotes")
        return value

    def _parse_choice(self, value: object, *_: object) -> object:
        if value not in self.choices:
            raise ValueError(f"'{value}' is not one of {', '.join(self.choices)}")
        return value

    def _parse_duration(self, value: object, *_: object) -> float:
        return parse_duration(value)

    def _parse_horizon(self, value: object, clock: Clock, _: Path) -> int:
        return clock.whole_steps(parse_duration(value))

    def _parse_file(self, value: object, _: Clock, data: Path) -> str:
        return str(existing_file(value, data))

    def _parse_siblings(self, value: object, *_: object) -> list[str]:
        if not isinstance(value, list) or not value:
            raise ValueError("must be a list of ids next to this node")
        if not all(isinstance(v, str) for v in value):
            raise ValueError(f"{value} holds something that is not an id")
        if len(set(value)) != len(value):
            raise ValueError(f"{value} names a node twice")
        return value

    def _parse_mapping(self, value: object, *_: object) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ValueError("must be a mapping")
        try:
            json.dumps(value)
        except TypeError as error:
            raise ValueError(f"holds a value that is not plain data: {error}") from None
        return value


@dataclass(frozen=True)
class Manifest:
    """A simulator type."""

    type: str
    summary: str
    engine: str
    role: str
    model: str
    folder: Path
    config: Mapping[str, Field]
    prepare: str | None = None
    accepts_children: bool = False
    observable: bool = False
    controllable: bool = False
    reads_voltage: bool = False
    one_of: tuple[tuple[str, ...], ...] = ()
    requires: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def horizon_field(self) -> str | None:
        """Return the config key that sets a controller's horizon."""
        return self._field_of_kind("horizon")

    @property
    def siblings_field(self) -> str | None:
        """Return the config key that lists what a controller controls."""
        return self._field_of_kind("siblings")

    def _field_of_kind(self, kind: str) -> str | None:
        return next((k for k, f in self.config.items() if f.kind == kind), None)


def existing_file(value: object, data: Path) -> Path:
    """Resolve a path given in an experiment against its data directory."""
    if not isinstance(value, str):
        raise ValueError(f"'{value}' is not a file name")
    path = (data / value).resolve()
    if not path.is_file():
        raise ValueError(f"file {path} does not exist")
    return path


def load_manifests(simulators: Path) -> dict[str, Manifest]:
    """Read every simulator folder, by type."""
    problems = Problems()
    found: dict[str, Manifest] = {}
    for path in sorted(simulators.glob(f"*/{MANIFEST}")):
        try:
            manifest = _read_manifest(path)
        except ExperimentError as error:
            problems.include(error)
            continue
        if manifest.type in found:
            other = found[manifest.type].folder
            problems.add(str(path), f"type '{manifest.type}' is already in {other}")
        found[manifest.type] = manifest
    problems.raise_if_any()
    if not found:
        raise ExperimentError([f"{simulators}: no simulator (*/{MANIFEST}) found"])
    return found


def _read_manifest(path: Path) -> Manifest:
    raw = read_yaml(path)
    problems = Problems()
    where = str(path)
    for key in sorted(raw.keys() - _MANIFEST_KEYS):
        problems.add(where, f"unknown key '{key}'")
    for key in ("type", "summary", "engine", "role", "model"):
        if not isinstance(raw.get(key), str):
            problems.add(where, f"'{key}' must be given as text")
    for key in _DEVICE_FLAGS:
        if not isinstance(raw.get(key, False), bool):
            problems.add(where, f"'{key}' must be true or false")
        elif raw.get(key) and raw.get("role") != "device":
            problems.add(where, f"'{key}' is only for devices")
    if raw.get("role") not in ROLES:
        problems.add(where, f"'role' must be one of {', '.join(ROLES)}")
    if (raw.get("role") == "grid") != bool(raw.get("prepare")):
        problems.add(where, "'prepare' is needed for grids and only for grids")
    fields: dict[str, Field] = {}
    for key, spec in (raw.get("config") or {}).items():
        try:
            fields[key] = _read_field(spec)
        except (ValueError, TypeError, pint.PintError) as error:
            problems.add(where, f"config.{key}: {error}")
    _check_fields(where, raw, fields, problems)
    problems.raise_if_any()
    return Manifest(
        type=raw["type"],
        summary=" ".join(raw["summary"].split()),
        engine=raw["engine"],
        role=raw["role"],
        model=raw["model"],
        folder=path.parent.resolve(),
        config=fields,
        prepare=raw.get("prepare"),
        **{flag: raw.get(flag, False) for flag in _DEVICE_FLAGS},
        one_of=tuple(tuple(group) for group in raw.get("one_of") or ()),
        requires={k: tuple(v) for k, v in (raw.get("requires") or {}).items()},
    )


def _check_fields(
    where: str, raw: Mapping[str, Any], fields: dict[str, Field], problems: Problems
) -> None:
    """Check what concerns more than one field."""
    kinds = [f.kind for f in fields.values()]
    for kind in ("horizon", "siblings"):
        if kind in kinds and raw.get("role") != "controller":
            problems.add(where, f"a '{kind}' field is only for controllers")
        if kinds.count(kind) > 1:
            problems.add(where, f"only one field of kind '{kind}' is allowed")
    if raw.get("role") == "grid":
        for key in sorted(fields.keys() & {*SOURCE_KEYS, "net"}):
            problems.add(where, f"config.{key}: the core defines this key for grids")
    named = {key for group in raw.get("one_of") or () for key in group}
    for key, others in (raw.get("requires") or {}).items():
        named |= {key, *others}
    for key in sorted(named - (raw.get("config") or {}).keys()):
        problems.add(where, f"'one_of' or 'requires' names unknown key '{key}'")


def _read_field(raw: object) -> Field:
    if not isinstance(raw, dict) or raw.get("kind") not in _KIND_KEYS:
        raise ValueError(f"'kind' must be one of {', '.join(_KIND_KEYS)}")
    kind = raw["kind"]
    unknown = raw.keys() - {"kind", "required", "default", "help"} - _KIND_KEYS[kind]
    if unknown:
        raise ValueError(f"unknown key(s) {', '.join(sorted(unknown))}")
    values = dict(raw)
    if kind == "quantity":
        if "unit" not in raw:
            raise ValueError("a quantity needs a 'unit'")
        for key in ("min", "max", "default"):
            if values.get(key) is not None:
                values[key] = _in_unit(values[key], raw["unit"])
        attribute = raw.get("infdb")
        if attribute is not None:
            if attribute not in INFDB_UNITS:
                raise ValueError(f"InfDB has no attribute '{attribute}'")
            conversion_factor(INFDB_UNITS[attribute], raw["unit"])
    elif kind == "duration" and raw.get("default") is not None:
        values["default"] = parse_duration(raw["default"])
    elif kind == "choice":
        values["choices"] = tuple(raw.get("choices") or ())
        if not values["choices"]:
            raise ValueError("a choice needs 'choices'")
    elif kind == "series":
        columns = {
            name: _read_column(name, c) for name, c in raw.get("columns", {}).items()
        }
        if not columns:
            raise ValueError("a series needs 'columns'")
        values["columns"] = columns
    elif kind == "horizon" and raw.get("default") is not None:
        parse_duration(raw["default"])  # its number of steps depends on the experiment
    if kind in ("file", "series", "siblings") and "default" in raw:
        raise ValueError(f"a field of kind '{kind}' cannot have a default")
    result = Field(**values)
    if result.default is None or kind in ("duration", "horizon"):
        return result
    if kind == "quantity":
        result.check_limits(result.default)
        return result
    default = getattr(result, f"_parse_{kind}")(result.default)
    return replace(result, default=default)


def _in_unit(value: object, unit: str) -> float:
    """Read a manifest's own number, whose unit stands right beside it."""
    units.Unit(unit)
    return float(value) if is_number(value) else parse_quantity(value, unit)  # type: ignore[arg-type]


def _read_column(name: str, raw: Mapping[str, Any]) -> Column:
    if "unit" not in raw or raw.keys() - {"unit", "required", "default"}:
        raise ValueError(f"column '{name}' takes unit, required and default")
    units.Unit(raw["unit"])
    default = raw.get("default")
    return Column(
        unit=raw["unit"],
        required=raw.get("required", False),
        default=None if default is None else float(default),
    )
