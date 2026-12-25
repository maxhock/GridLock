"""The `machines` section of an experiment."""

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from gridlock.errors import Problems

HERE = "here"
"""How a list of SSH hosts names the computer that runs the core."""

VIAS = ("ssh", "slurm")
# Below the range the systems hand out for outgoing connections (32768 on Linux).
_DEFAULT_PORTS = range(12000, 32000)
_KEYS = {"via", "hosts", "address", "ports", "directory"}
_PORTS = re.compile(r"(\d+)-(\d+)")


@dataclass(frozen=True)
class MachinesConfig:
    """Which machines take part, and how they reach the core."""

    via: str = "local"
    hosts: tuple[str, ...] = ()
    address: str | None = None
    """The core's address as the machines see it; found out if not given."""
    ports: range = _DEFAULT_PORTS
    directory: str = ".gridlock"
    """Where a host keeps its files, relative to the home directory there."""

    def uses_here(self) -> bool:
        """Whether simulators run from the environments on this computer."""
        return self.via != "ssh" or HERE in self.hosts


def read_machines(raw: object, problems: Problems) -> MachinesConfig:
    """Read the section; without one everything runs on this computer."""
    if raw is None:
        return MachinesConfig()
    if raw == "slurm":
        raw = {"via": "slurm"}
    if not isinstance(raw, Mapping) or raw.get("via") not in VIAS:
        problems.add(
            "machines", f"must be slurm, or a mapping with via: {'|'.join(VIAS)}"
        )
        return MachinesConfig()
    for key in sorted(map(str, raw.keys() - _KEYS)):
        problems.add(f"machines.{key}", "unknown key")
    values: dict[str, Any] = {"via": raw["via"]}
    readers = {
        "hosts": _hosts,
        "address": _address,
        "ports": _ports,
        "directory": _directory,
    }
    for key, read in readers.items():
        if key in raw:
            try:
                values[key] = read(raw[key])
            except ValueError as error:
                problems.add(f"machines.{key}", error)
    if raw["via"] == "ssh" and "hosts" not in raw:
        problems.add("machines.hosts", "missing; name the SSH hosts to use")
    if raw["via"] == "slurm":
        for key in sorted(raw.keys() & {"hosts", "directory"}):
            problems.add(f"machines.{key}", "comes from the SLURM job, leave it out")
    return MachinesConfig(**values)


def _text(value: object) -> str:
    # A leading dash would be an option to ssh, not a name.
    if not isinstance(value, str) or not value or value.startswith("-"):
        raise ValueError(f"'{value}' is not a name")
    return value


def _directory(value: object) -> str:
    """Return a path for a command that starts in the home directory of a host."""
    text = _text(value)
    path = text[2:].lstrip("/") if text.startswith("~/") else text
    if not path or path[0] in "~-" or "$" in path:
        # Quoted on the host, a tilde or $USER would become a folder of that name.
        raise ValueError(f"'{text}' must be a path like ~/folder or /disk/folder")
    return path


def _hosts(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"must be a list of SSH hosts; '{HERE}' is this computer")
    hosts = tuple(map(_text, value))
    if len(set(hosts)) != len(hosts):
        raise ValueError("names a host twice")
    return hosts


def _address(value: object) -> str:
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError:
        raise ValueError(f"'{value}' is not an IPv4 address") from None


def _ports(value: object) -> range:
    match = _PORTS.fullmatch(str(value))
    if not match or not 1024 <= int(match[1]) <= int(match[2]) < 65536:
        raise ValueError(f"'{value}' is not a range like 23000-23099, from 1024 on")
    return range(int(match[1]), int(match[2]) + 1)
