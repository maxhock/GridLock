"""From instances to processes: ports, keys and the spec file of each process."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gridlock.clock import Clock
from gridlock.experiment import SITE, Convergence
from gridlock.manifests import Manifest
from gridlock.planning import Instance


@dataclass
class Ports:
    """What an instance sends and receives, in the form of the process spec."""

    inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class Process:
    """One OS process: instances of one simulator on one grid level."""

    name: str
    manifest: Manifest
    instances: tuple[Instance, ...]


class Wiring:
    """Derives every port from roles and positions in the tree."""

    def __init__(self, roots: Sequence[Instance], convergence: Convergence) -> None:
        """Wire all instances below the root grids."""
        self.ports: dict[str, Ports] = defaultdict(Ports)
        self._power = convergence.power_tolerance_w
        self._voltage = convergence.voltage_tolerance
        for root in roots:
            for instance in root.walk():
                self._wire(instance)

    def _wire(self, instance: Instance) -> None:
        if instance.role != "controller":
            for quantity in ("p_w", "q_var"):
                key = self._publish(instance, quantity, self._power)
                if instance.grid:
                    port = f"load_{instance.driven_load}/{quantity}"
                    self._subscribe(instance.grid, port, key, wait=True)
        if instance.grid and instance.role == "grid":
            self._read_voltage(instance, "slack/vm_pu")
        elif instance.node.manifest.reads_voltage:
            self._read_voltage(instance, "vm_pu")
        for child in instance.children:
            if child.role == "controller":
                self._wire_controller(child, instance)

    def _read_voltage(self, reader: Instance, port: str) -> None:
        assert reader.grid
        source = f"load_{reader.driven_load}/vm_pu"
        key = self._publish(reader.grid, source, self._voltage)
        # Not awaited: grid and load would wait for each other. The first solve of a
        # step uses the last known voltage, or none at all.
        self._subscribe(reader, port, key, wait=False)

    def _wire_controller(self, controller: Instance, site: Instance) -> None:
        members = {SITE: site} | {c.node.id: c for c in site.children}
        for id_, member in members.items():
            if member.node.manifest.observable:
                key = self._publish(member, "state", None)
                self._subscribe(controller, f"{id_}/state", key, wait=True)
        for id_ in controller.node.controls:
            key = self._publish(controller, f"{id_}/setpoint_w", self._power)
            self._subscribe(members[id_], "setpoint_w", key, wait=True)

    def _publish(self, instance: Instance, port: str, tolerance: float | None) -> str:
        """Add an output, a json one if it has no tolerance; return its key."""
        key = f"{instance.name}/{port}"
        output: dict[str, Any] = {"type": "json", "key": key}
        if tolerance is not None:
            output |= {"type": "double", "tolerance": tolerance}
        self.ports[instance.name].outputs[port] = output
        return key

    def _subscribe(self, instance: Instance, port: str, key: str, wait: bool) -> None:
        kind = "json" if port.endswith("state") else "double"
        new = {"type": kind, "wait": wait, "sources": []}
        self.ports[instance.name].inputs.setdefault(port, new)["sources"].append(key)


def group(roots: Sequence[Instance], processes: Mapping[str, int]) -> list[Process]:
    """Put the instances into processes.

    Instances in one process must not feed each other. Of one type, only grids can,
    and those are on different levels.
    """
    groups: dict[tuple[str, int], list[Instance]] = defaultdict(list)
    for root in roots:
        for instance in root.walk():
            groups[instance.node.manifest.type, instance.level].append(instance)
    counters: dict[str, int] = defaultdict(int)
    result = []
    for (type_, _), members in groups.items():
        parts = min(processes.get(type_, 1), len(members))
        for part in range(parts):
            chunk = members[
                len(members) * part // parts : len(members) * (part + 1) // parts
            ]
            name = f"{type_}-{counters[type_]}"
            counters[type_] += 1
            result.append(Process(name, chunk[0].node.manifest, tuple(chunk)))
    return result


def spec_file(process: str) -> str:
    """Return where the spec of a process is in the run directory."""
    return f"spec/{process}.json"


def write_specs(
    processes: Sequence[Process],
    wiring: Wiring,
    clock: Clock,
    max_rounds: int,
    run_dir: Path,
) -> None:
    """Write the spec file of every process, with every file it names beside it.

    Paths in a spec are relative to the run directory, which can then be copied to
    another machine.
    """
    (run_dir / "spec").mkdir(parents=True, exist_ok=True)
    copies = _Copies(run_dir)
    for process in processes:
        spec = {
            "process": process.name,
            "type": process.manifest.type,
            "model": process.manifest.model,
            "clock": {
                "start": clock.start.isoformat(),
                "step_s": clock.step_s,
                "steps": clock.steps,
            },
            "max_rounds": max_rounds,
            "peers": [p.name for p in processes if p is not process],
            "instances": [
                {
                    "name": instance.name,
                    **_config(instance, run_dir, copies),
                    "forecast_steps": instance.node.forecast_steps,
                    "series": {
                        key: path.relative_to(run_dir).as_posix()
                        for key, path in instance.series.items()
                    },
                    "inputs": wiring.ports[instance.name].inputs,
                    "outputs": wiring.ports[instance.name].outputs,
                }
                for instance in process.instances
            ],
        }
        path = run_dir / spec_file(process.name)
        path.write_text(json.dumps(spec, indent=1), encoding="utf-8")


def _config(instance: Instance, run_dir: Path, copies: "_Copies") -> dict[str, Any]:
    """Split an instance's config into values, and paths in the run directory."""
    fields = instance.node.manifest.config
    config = dict(instance.config)
    files = {
        key: copies.add(Path(config.pop(key)))
        for key, value in instance.config.items()
        if key in fields and fields[key].kind == "file" and value is not None
    }
    if instance.net:
        files["net"] = Path(config.pop("net")).relative_to(run_dir).as_posix()
    return {"config": config, "files": files}


class _Copies:
    """Copies files into the run directory, each content once."""

    def __init__(self, run_dir: Path) -> None:
        self._folder = run_dir / "files"
        self._names: dict[Path, str] = {}

    def add(self, source: Path) -> str:
        """Return the path of the copy, relative to the run directory."""
        if source not in self._names:
            content = source.read_bytes()
            name = f"{hashlib.sha256(content).hexdigest()[:12]}_{source.name}"
            self._folder.mkdir(exist_ok=True)
            (self._folder / name).write_bytes(content)
            self._names[source] = f"{self._folder.name}/{name}"
        return self._names[source]
