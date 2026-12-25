"""The machines of a run, which process goes where, and a test of the network."""

import contextlib
import logging
import os
import random
import socket
import subprocess
import tempfile
import threading
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from gridlock.environments import PythonFinder
from gridlock.errors import RunError
from gridlock.machines.config import HERE, MachinesConfig
from gridlock.machines.machine import Local, Machine
from gridlock.machines.slurm import job_nodes
from gridlock.machines.ssh import SshHost
from gridlock.manifests import Manifest
from gridlock.wiring import Process

log = logging.getLogger(__name__)

_CHECK_TIMEOUT_S = 120.0
_ANSWER_TIMEOUT_S = 10.0
_ACCEPT_S = 0.2


@dataclass(frozen=True)
class Fleet:
    """The machines of a run, ready to start its processes."""

    places: Mapping[str, Machine]
    """The machine of every process, by process name."""
    ports: range
    """The broker takes the first two, then one for each process."""
    several: bool

    def port(self, index: int) -> int:
        """Return the port the process with this index listens on."""
        return self.ports[2 + index]


@contextmanager
def open_fleet(
    config: MachinesConfig,
    processes: Sequence[Process],
    python_for: PythonFinder,
    run_dir: Path,
) -> Iterator[Fleet]:
    """Prepare every machine for its share of the processes."""
    machines = _find_machines(config, python_for)
    # Processes of one type follow each other, so dealing them out spreads each type.
    places = {p.name: machines[i % len(machines)] for i, p in enumerate(processes)}
    used = [machine for machine in machines if machine in places.values()]
    ports = _free_ports(2 + len(processes), config.ports)
    try:
        with ThreadPoolExecutor(len(used)) as pool:
            list(pool.map(lambda m: _install(m, processes, places, run_dir), used))
        if config.via != "local":
            _check_network(processes, places, ports)
        yield Fleet(places, ports, several=config.via != "local")
    finally:
        for machine in used:
            try:
                machine.close()
            except RunError as error:
                # Leftovers are a nuisance; the run and its own error matter more.
                log.warning("Could not clean up: %s", error)


def _find_machines(config: MachinesConfig, python_for: PythonFinder) -> list[Machine]:
    if config.via == "local":
        return [Local(python_for)]
    if config.via == "slurm":
        nodes, address = job_nodes(python_for)
        core = config.address or _own_address(address)
        for node in nodes:
            node.core_address = core
        return [*nodes]

    def connect(host: str) -> Machine:
        if host == HERE:
            return Local(python_for, HERE)
        return SshHost(host, config.directory, config.address)

    with ThreadPoolExecutor(len(config.hosts)) as pool:
        return list(pool.map(connect, config.hosts))


def _install(
    machine: Machine,
    processes: Sequence[Process],
    places: Mapping[str, Machine],
    run_dir: Path,
) -> None:
    here = [p.manifest for p in processes if places[p.name] is machine]
    machine.install(list({m.type: m for m in here}.values()), run_dir)


def _own_address(peer: str) -> str:
    """Return our address on the network that leads to a peer; sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((peer, 9))
        return probe.getsockname()[0]


def _free_ports(count: int, allowed: range) -> range:
    """Find free ports in a row; a random place keeps simultaneous runs apart."""
    if count > len(allowed):
        raise RunError(
            f"this run needs {count} ports, but machines.ports allows {len(allowed)}"
        )
    starts = range(allowed.start, allowed.stop - count + 1)
    # Every place is tried, or the only gap in a narrow range could be missed.
    for first in random.sample(starts, len(starts)):
        if all(_is_free(port) for port in range(first, first + count)):
            return range(first, first + count)
    raise RunError(
        f"found no {count} free ports in a row in {allowed.start}-{allowed.stop - 1}"
    )


def _is_free(port: int) -> bool:
    with contextlib.suppress(OSError), socket.socket() as probe:
        if os.name != "nt":
            # The ports of a run that just ended rest for a minute in TIME_WAIT, but
            # can be listened on. On Windows the option would hide a real listener.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("", port))
        return True
    return False


def _check_network(
    processes: Sequence[Process], places: Mapping[str, Machine], ports: range
) -> None:
    """Try both directions of every connection, before HELICS would wait for ever."""
    listeners: dict[Machine, list[str]] = defaultdict(list)
    for process, port in zip(processes, ports[2:], strict=True):
        listeners[places[process.name]].append(str(port))
    # Any simulator of a machine will do: each environment has the SDK.
    manifests = {places[process.name]: process.manifest for process in processes}
    with _answering(ports[0]):
        for machine, own_ports in listeners.items():
            module = ["-m", "gridlock_sdk.network", machine.core_address]
            command = [*module, str(ports[0]), *own_ports]
            failed, text = _run(machine, manifests[machine], command)
            if failed:
                raise RunError(
                    f"the network test of {machine.name} failed: {text}\n"
                    f"If a connection is blocked, open TCP ports {ports.start}-"
                    f"{ports.stop - 1} between all machines (machines.ports fixes the "
                    "range), or set machines.address to an address of this computer "
                    "they can reach."
                )


def _run(
    machine: Machine, manifest: Manifest, arguments: Sequence[str]
) -> tuple[bool, str]:
    """Run something short on a machine; return whether it failed, and its output."""
    with tempfile.TemporaryFile() as output, tempfile.NamedTemporaryFile() as errors:
        child = machine.start(manifest, arguments, output, errors)  # type: ignore[arg-type]
        try:
            code = child.wait(_CHECK_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return True, f"no answer within {_CHECK_TIMEOUT_S:g} s"
        finally:
            child.kill()
            child.communicate()
        errors.seek(0)
        return bool(code), errors.read().decode(errors="replace").strip()


@contextmanager
def _answering(port: int) -> Iterator[None]:
    """Connect back to everybody who connects and says where they listen."""
    done = threading.Event()
    try:
        listener = socket.create_server(("", port))
    except OSError as error:
        # Another run may have found the same ports free at the same moment.
        raise RunError(f"port {port} was taken by another program: {error}") from error
    with listener as server:
        server.settimeout(_ACCEPT_S)
        thread = threading.Thread(target=_answer, args=(server, done), daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            # A thread still waiting for callers would keep the port from the broker.
            thread.join()


def _answer(server: socket.socket, done: threading.Event) -> None:
    while not done.is_set():
        with contextlib.suppress(OSError, ValueError):
            caller, _ = server.accept()
            with caller:
                caller.settimeout(_ANSWER_TIMEOUT_S)
                host, port = caller.makefile().readline().split()
                socket.create_connection((host, int(port)), _ANSWER_TIMEOUT_S).close()
