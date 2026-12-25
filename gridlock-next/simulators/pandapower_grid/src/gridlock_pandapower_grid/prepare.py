"""Turn grid sources into nets that only co-simulated instances drive.

Run as `python -m gridlock_pandapower_grid.prepare request.json response.json`.
"""

import argparse
import difflib
import inspect
import json
import logging
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandapower as pp
import pandapower.networks
import pandas as pd
from pandapower.control import ConstControl
from pandapower.toolbox import clear_result_tables

from gridlock_pandapower_grid.powerflow import SOLVER

log = logging.getLogger("gridlock.prepare")

# Columns through which an element injects or draws power on its own.
_PHASES = [f"{q}_{p}_{u}" for q, u in (("p", "mw"), ("q", "mvar")) for p in "abc"]
_INJECTIONS = {
    "load": ["p_mw", "q_mvar"],
    "sgen": ["p_mw", "q_mvar"],
    "storage": ["p_mw", "q_mvar"],
    "gen": ["p_mw"],
    "asymmetric_load": _PHASES,
    "asymmetric_sgen": _PHASES,
    "motor": ["pn_mech_mw"],
    "ward": ["ps_mw", "qs_mvar", "pz_mw", "qz_mvar"],
    "xward": ["ps_mw", "qs_mvar", "pz_mw", "qz_mvar"],
    "dcline": ["p_mw"],
    "load_dc": ["p_dc_mw"],
}
_ZIP_SHARES = [f"const_{k}_{q}_percent" for k in "zi" for q in "pq"]
_NOT_ATTRIBUTES = {
    "name",
    "bus",
    "in_service",
    "scaling",
    *_INJECTIONS["load"],
    *_ZIP_SHARES,
}


class GridError(ValueError):
    """A grid source that cannot be simulated."""


def prepare(source: dict[str, str], output: Path) -> dict[str, Any]:
    """Read, normalise and check one net, write it, and describe it."""
    net = read_net(source)
    if not net.load.index.is_unique:
        raise GridError("load indices are not unique")
    normalise(net)
    slacks = _slacks(net)
    try:
        pp.runpp(net, **SOLVER)
    except pp.LoadflowNotConverged as error:
        raise GridError("the power flow without any load has no solution") from error
    loads = _loads(net)
    clear_result_tables(net)
    output.parent.mkdir(parents=True, exist_ok=True)
    pp.to_json(net, str(output))
    return {"buses": len(net.bus), "slacks": slacks, "loads": loads}


def read_net(source: dict[str, str]) -> pp.pandapowerNet:
    """Load a pandapower file or build a network of `pandapower.networks`."""
    match source:
        case {"file": path}:
            return _read_file(Path(path))
        case {"network": name}:
            return _build_network(name)
    raise GridError(f"unknown source {source}; expected 'file' or 'network'")


def normalise(net: pp.pandapowerNet) -> None:
    """Remove every injection of the net's own, keeping its elements.

    Loads become constant-power sinks: an instance publishes what its load really
    draws, so scaling or a voltage dependence here would count twice.
    """
    removed = {}
    for element, columns in _INJECTIONS.items():
        table = net[element]
        if table.empty:
            continue
        active = [c for c in columns if c in table and c.startswith("p")]
        scaling = table.scaling if "scaling" in table else 1.0
        power = table[active].sum(axis=1) * scaling * table.in_service
        if power.any():
            removed[element] = f"{power.sum():.4g} MW"
        net[element][[c for c in columns if c in table]] = 0.0
    net.load["scaling"] = 1.0
    net.load[[c for c in _ZIP_SHARES if c in net.load]] = 0.0
    if removed:
        log.warning("static power removed, only instances drive the grid: %s", removed)
    _disable_injecting_controllers(net)


def _disable_injecting_controllers(net: pp.pandapowerNet) -> None:
    for index, controller in net.controller.object[net.controller.in_service].items():
        targets = {
            getattr(controller, "element", None),
            getattr(controller, "output_element", None),
        }
        # A ConstControl replays a profile on pandapower's own clock, which never runs.
        if isinstance(controller, ConstControl) or targets & _INJECTIONS.keys():
            net.controller.loc[index, "in_service"] = False
            log.warning("controller %s disabled: %s sets power", index, controller)


def _read_file(path: Path) -> pp.pandapowerNet:
    readers = {".json": pp.from_json, ".xlsx": pp.from_excel}
    reader = readers.get(path.suffix.lower())
    if reader is None:
        raise GridError(f"{path}: expected one of {sorted(readers)}")
    if not path.is_file():
        raise GridError(f"{path} does not exist")
    try:
        return reader(str(path))
    except Exception as error:  # the readers raise whatever a broken file triggers
        raise GridError(f"{path} cannot be read: {error!r}") from error


def _build_network(name: str) -> pp.pandapowerNet:
    networks = _networks()
    if name not in networks:
        close = difflib.get_close_matches(name, networks, n=5, cutoff=0.4)
        hint = f"did you mean {', '.join(close)}?" if close else "no similar name"
        raise GridError(f"pandapower.networks has no network '{name}'; {hint}")
    # Some Kerber networks draw cable types at random; a run must be reproducible.
    random.seed(name)
    return networks[name]()


def _networks() -> dict[str, Callable[..., Any]]:
    """Return the functions of `pandapower.networks` that need no arguments."""
    variadic = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    return {
        name: function
        for name, function in inspect.getmembers(
            pandapower.networks, inspect.isfunction
        )
        if function.__module__.startswith("pandapower.networks.")
        and not name.startswith("_")
        and all(
            p.default is not p.empty or p.kind in variadic
            for p in inspect.signature(function).parameters.values()
        )
    }


def _slacks(net: pp.pandapowerNet) -> list[dict[str, Any]]:
    if (net.gen.slack.astype(bool) & net.gen.in_service).any():
        raise GridError("a generator acts as slack; replace it by an ext_grid")
    buses = net.ext_grid.bus[net.ext_grid.in_service]
    supplied = [int(bus) for bus in buses if net.bus.in_service[bus]]
    if not supplied:
        raise GridError("no ext_grid in service, nothing supplies the grid")
    return [{"bus": bus, "vn_kv": float(net.bus.vn_kv[bus])} for bus in supplied]


def _loads(net: pp.pandapowerNet) -> dict[str, dict[str, Any]]:
    """Describe the loads that can carry an instance."""
    usable = net.load.in_service & net.res_bus.vm_pu.loc[net.load.bus].notna().array
    if not usable.all():
        log.warning(
            "loads %s are out of service or not connected to a slack; "
            "nothing can be placed on them",
            net.load.index[~usable].tolist(),
        )
    extra = [column for column in net.load if column not in _NOT_ATTRIBUTES]
    return {
        str(index): {
            "bus": int(row["bus"]),
            "vn_kv": float(net.bus.vn_kv[row["bus"]]),
            "name": _scalar(row["name"]),
            "attributes": {
                column: _scalar(row[column])
                for column in extra
                if pd.api.types.is_scalar(row[column])
            },
        }
        for index, row in net.load[usable].astype(object).iterrows()
    }


def _scalar(value: Any) -> Any:  # noqa: ANN401 - any cell of a table
    """Return a cell as JSON knows it."""
    if pd.isna(value):
        return None
    return value.item() if hasattr(value, "item") else value


def main() -> None:
    """Prepare every net of a request, reporting all problems at once."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("response", type=Path)
    args = parser.parse_args()
    logging.basicConfig(format="%(levelname)s %(message)s")
    log.setLevel(logging.INFO)  # names the net the warnings that follow are about
    request = json.loads(args.request.read_text(encoding="utf-8"))
    nets, problems = {}, []
    for name, job in request["nets"].items():
        log.info("preparing %s", name)
        try:
            nets[name] = prepare(job["source"], Path(job["output"]))
        except GridError as error:
            problems.append(f"{name}: {error}")
    if problems:
        raise SystemExit("Cannot use these grids:\n" + "\n".join(problems))
    args.response.write_text(json.dumps({"nets": nets}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
