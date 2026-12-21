"""The interface of a federate class: what it reads, what it publishes, in which unit.

A federate folder can carry an `interface.yaml`. It lists the values that cross between
that federate and others, each with a type, a unit and, for a number in the iteration
loop, the tolerance below which a change is not worth sending. composegen reads it in
place and gives unit and tolerance to CST's group API, which writes them into the
federate's HELICS config. HELICS then converts the unit and applies the tolerance, so
the federate needs no code for either.

    class: battery
    inputs:
      - {name: request, type: double, unit: W}
    outputs:
      - {name: battery_power, type: double, unit: W, tolerance: 0.1}
      - {name: state, type: string, record: true}

A file names no peer. The experiment tree says which federates are neighbours, and
composegen connects an output to the input of the same name on the neighbour, so the
same battery works under any controller that declares `request`. `check_neighbours`
refuses a link before anything is written: an input nobody publishes, an output nobody
reads, a name two neighbours publish, a different type, or units that cannot convert.

`record: true` is a results record: logged once per step, never part of the iteration.
A neighbour may still read it (the HEMS reads the house's `state`), and then only the
reader's side is registered.

`tolerance` is optional. A link without one sends every change, which is what a
federate that does not iterate needs. Only a link in the iteration loop gets one.

`iterates: true` at the top says the class settles an exchange with its neighbours by
iterating within a step (see `federates/template/iterating.py`). It needs a tolerance on
at least one double it publishes, or every change counts and the rounds never end.
When any class in the experiment iterates, composegen makes the grid that waits for the
current time restrictive, so it is not granted its time before the others have settled.

A name may contain `{idx}`, which stands for one value per pandapower load index the
federate occupies (`load_{idx}/voltage`). `upstream: true` marks a value on the link to
the grid a federate sits under. A grid under another grid needs it, because one file
then holds both its own loads' values and its upstream ones under the same names.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any

import yaml

# unit -> (quantity, factor to the base unit of that quantity). HELICS converts between
# units of one quantity; `check_neighbours` refuses anything else.
UNITS: dict[str, tuple[str, float]] = {
    "W": ("power", 1.0),
    "kW": ("power", 1e3),
    "VAr": ("reactive", 1.0),
    "kVAr": ("reactive", 1e3),
    "degC": ("temperature", 1.0),
    "pu": ("voltage", 1.0),
    "": ("fraction", 1.0),
}


@dataclass(frozen=True)
class Value:
    """One value that crosses between two federates."""

    name: str
    type: str = "double"
    unit: str = ""
    tolerance: float | None = None  # in `unit`; None: every change is sent
    record: bool = False
    upstream: bool = False  # on the link to the grid this federate sits under


@dataclass(frozen=True)
class Interface:
    cls: str
    inputs: tuple[Value, ...]
    outputs: tuple[Value, ...]
    # The class settles an exchange with its neighbours by iterating within a step.
    iterates: bool = False

    def part(self, upstream: bool) -> Interface:
        """Only the values on the link to the grid above (`upstream`) or all others."""
        return Interface(
            self.cls,
            tuple(v for v in self.inputs if v.upstream == upstream),
            tuple(v for v in self.outputs if v.upstream == upstream),
            self.iterates,
        )

    def expanded(self, indices: list[int]) -> Interface:
        """Every `{idx}` name once per load index, in index order."""
        return Interface(
            self.cls,
            _expand(self.inputs, indices),
            _expand(self.outputs, indices),
            self.iterates,
        )


def _expand(values: tuple[Value, ...], indices: list[int]) -> tuple[Value, ...]:
    fixed = [v for v in values if "{idx}" not in v.name]
    templated = [v for v in values if "{idx}" in v.name]
    return tuple(
        fixed
        + [
            replace(v, name=v.name.format(idx=idx))
            for idx in indices
            for v in templated
        ]
    )


def parse(document: dict[str, Any]) -> Interface:
    """An `Interface` from the parsed YAML; raises naming what is wrong."""
    cls = document.get("class")
    if not cls:
        raise ValueError("an interface needs a 'class'")
    inputs = tuple(_value(cls, v) for v in document.get("inputs") or [])
    outputs = tuple(_value(cls, v) for v in document.get("outputs") or [])
    duplicates = sorted(
        {
            name
            for values in (inputs, outputs)
            for name, count in Counter(v.name for v in values).items()
            if count > 1
        }
    )
    if duplicates:
        raise ValueError(f"{cls}: a name is declared twice: {duplicates}")
    iterates = document.get("iterates", False)
    if not isinstance(iterates, bool):
        raise ValueError(f"{cls}: 'iterates' must be true or false, got {iterates!r}")
    if iterates and not any(
        v.tolerance is not None for v in outputs if v.type == "double"
    ):
        # Without a tolerance every change counts as new, and the rounds never end.
        raise ValueError(
            f"{cls}: a class that iterates needs a tolerance on at least one "
            f"double it publishes"
        )
    return Interface(cls, inputs, outputs, iterates)


def _value(cls: str, entry: dict[str, Any]) -> Value:
    unknown = set(entry) - {f.name for f in fields(Value)}
    if unknown:
        raise ValueError(f"{cls}: unknown fields {sorted(unknown)} in {entry}")
    if not entry.get("name"):
        raise ValueError(f"{cls}: a value needs a 'name': {entry}")
    if entry.get("type", "double") not in ("double", "string"):
        raise ValueError(
            f"{cls}.{entry['name']}: type must be 'double' or 'string', "
            f"got {entry['type']!r}"
        )
    value = Value(
        name=entry["name"],
        type=entry.get("type", "double"),
        unit=entry.get("unit", ""),
        tolerance=entry.get("tolerance"),
        record=bool(entry.get("record", False)),
        upstream=bool(entry.get("upstream", False)),
    )
    where = f"{cls}.{value.name}"
    if value.type == "double" and value.unit not in UNITS:
        raise ValueError(f"{where}: unknown unit {value.unit!r}")
    if value.tolerance is not None and value.type != "double":
        raise ValueError(f"{where}: only a double has a tolerance")
    return value


def load(path: str | Path) -> Interface:
    return parse(yaml.safe_load(Path(path).read_text()))


def convertible(unit_from: str, unit_to: str) -> bool:
    return UNITS[unit_from][0] == UNITS[unit_to][0]


def check_neighbours(mine: Interface, others: list[Interface]) -> list[str]:
    """What is wrong with the links between `mine` and its neighbours, as sentences.

    Names connect: an output of one side meets the input of the same name on the other.
    Every input of `mine` needs exactly one neighbour that publishes it, every output
    of `mine` that is not a record needs a reader, and each neighbour must read what it
    publishes and find what it reads. Types must be equal and units convertible.
    Empty if it all fits.
    """
    problems: list[str] = []
    for name in sorted({i.name for i in mine.inputs}):
        senders = [o.cls for o in others if any(v.name == name for v in o.outputs)]
        if not senders:
            problems.append(f"{mine.cls} reads '{name}', which no neighbour publishes")
        elif len(senders) > 1:
            problems.append(f"{mine.cls} reads '{name}' from {sorted(senders)}")
    for out in mine.outputs:
        if not out.record and not any(
            i.name == out.name for o in others for i in o.inputs
        ):
            problems.append(f"{mine.cls} publishes '{out.name}', which nobody reads")
    for other in others:
        problems += _one_neighbour(mine, other)
    return problems


def _one_neighbour(mine: Interface, other: Interface) -> list[str]:
    problems: list[str] = []
    for out in other.outputs:
        if not out.record and not any(i.name == out.name for i in mine.inputs):
            problems.append(
                f"{other.cls} publishes '{out.name}', which {mine.cls} "
                f"does not read"
            )
    for inp in other.inputs:
        if not any(o.name == inp.name for o in mine.outputs):
            problems.append(
                f"{other.cls} reads '{inp.name}', which {mine.cls} does not publish"
            )
    for sender, receiver in ((mine, other), (other, mine)):
        for out in sender.outputs:
            reader = next((i for i in receiver.inputs if i.name == out.name), None)
            if reader is not None:
                problems += _types_fit(sender, out, receiver, reader)
    return problems


def _types_fit(
    sender: Interface, out: Value, receiver: Interface, inp: Value
) -> list[str]:
    if inp.type != out.type:
        return [
            (
                f"'{out.name}': {sender.cls} sends {out.type}, "
                f"{receiver.cls} reads {inp.type}"
            )
        ]
    if out.type == "double" and not convertible(out.unit, inp.unit):
        return [
            (
                f"'{out.name}': {sender.cls} sends {out.unit or 'a fraction'}, "
                f"{receiver.cls} reads {inp.unit or 'a fraction'}, which cannot convert"
            )
        ]
    return []
