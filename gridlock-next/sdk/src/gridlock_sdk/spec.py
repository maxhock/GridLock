"""Read the process spec the core wrote (see docs/architecture.md, "Process spec").

A spec lies in `<run directory>/spec/`. Its paths are relative to the run directory,
which may have been copied to another machine.
"""

import csv
import importlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from gridlock_sdk.model import Clock, Context, Model


@dataclass(frozen=True)
class InputPort:
    """An input fed by one or more publications; numeric sources are summed."""

    is_json: bool
    wait: bool
    sources: tuple[str, ...]


@dataclass(frozen=True)
class OutputPort:
    """An output and how far it must move before others are told again."""

    is_json: bool
    key: str
    tolerance: float


@dataclass(frozen=True)
class InstanceSpec:
    """One model instance with its wiring."""

    name: str
    context: Context
    inputs: Mapping[str, InputPort]
    outputs: Mapping[str, OutputPort]


@dataclass(frozen=True)
class ProcessSpec:
    """Everything one process needs to take part in a run."""

    process: str
    model: str
    clock: Clock
    max_rounds: int
    peers: tuple[str, ...]
    instances: tuple[InstanceSpec, ...]

    def model_class(self) -> type[Model]:
        """Import the simulator's model class."""
        module_name, _, class_name = self.model.partition(":")
        model_class = getattr(importlib.import_module(module_name), class_name)
        if not issubclass(model_class, Model):
            raise TypeError(f"{self.model} is not a gridlock_sdk.Model")
        return model_class


def read_spec(path: Path) -> ProcessSpec:
    """Parse a process spec file, loading every series it names once."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    clock = Clock(
        start=datetime.fromisoformat(raw["clock"]["start"]),
        step_s=float(raw["clock"]["step_s"]),
        steps=int(raw["clock"]["steps"]),
    )
    tables: dict[str, dict[str, list[float]]] = {}
    return ProcessSpec(
        process=raw["process"],
        model=raw["model"],
        clock=clock,
        max_rounds=int(raw["max_rounds"]),
        peers=tuple(raw["peers"]),
        instances=tuple(
            _instance(i, clock, path.resolve().parents[1], tables)
            for i in raw["instances"]
        ),
    )


def _instance(
    raw: dict[str, Any],
    clock: Clock,
    run_dir: Path,
    tables: dict[str, dict[str, list[float]]],
) -> InstanceSpec:
    inputs = {
        port: InputPort(p["type"] == "json", bool(p.get("wait")), tuple(p["sources"]))
        for port, p in raw["inputs"].items()
    }
    outputs = {
        port: OutputPort(p["type"] == "json", p["key"], float(p.get("tolerance", 0)))
        for port, p in raw["outputs"].items()
    }
    forecast_steps = int(raw.get("forecast_steps", 0))
    series = {}
    for field, table_path in raw.get("series", {}).items():
        if table_path not in tables:
            tables[table_path] = _read_table(run_dir / table_path)
        series[field] = tables[table_path]
        _check_length(raw["name"], field, series[field], clock.steps + forecast_steps)
    files = {key: str(run_dir / path) for key, path in raw.get("files", {}).items()}
    context = Context(
        name=raw["name"],
        config=raw["config"] | files,
        clock=clock,
        forecast_steps=forecast_steps,
        series=series,
        inputs=frozenset(inputs),
        outputs=frozenset(outputs),
    )
    return InstanceSpec(raw["name"], context, inputs, outputs)


def _read_table(path: Path) -> dict[str, list[float]]:
    """Read an aligned series: a header, then one row per step."""
    with path.open(newline="", encoding="utf-8") as handle:
        rows = csv.reader(handle)
        header = next(rows)
        columns = list(zip(*rows, strict=True))
    if not columns:
        raise ValueError(f"Series {path} has no rows")
    named = zip(header, columns, strict=True)
    return {name: [float(value) for value in column] for name, column in named}


def _check_length(
    instance: str, field: str, table: Mapping[str, list[float]], needed: int
) -> None:
    short = {name: len(col) for name, col in table.items() if len(col) < needed}
    if short:
        raise ValueError(
            f"{instance}: series '{field}' needs {needed} rows, has {short}"
        )
