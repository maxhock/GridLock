"""Several machines: the experiment section, and the network test before a run."""

import os
import runpy
import socket
import threading
from pathlib import Path

import pytest
from toys import grid, home

from gridlock.errors import ExperimentError, RunError
from gridlock.machines import fleet
from gridlock.machines.fleet import _answering, _check_network, _free_ports
from gridlock.machines.machine import Local
from gridlock.machines.ssh import SshHost

# By path, because the core does not depend on the SDK.
SDK = Path(__file__).parents[1] / "sdk" / "src" / "gridlock_sdk"
check = runpy.run_path(str(SDK / "network.py"))["check"]


@pytest.mark.parametrize(
    ("machines", "problem"),
    [
        ("ssh", "must be slurm, or"),
        ({"hosts": ["a"]}, "must be slurm, or"),
        ({"via": "ssh"}, "machines.hosts: missing"),
        ({"via": "ssh", "hosts": []}, "machines.hosts: must be a list"),
        ({"via": "ssh", "hosts": ["a", "a"]}, "names a host twice"),
        ({"via": "ssh", "hosts": ["-oProxyCommand=x"]}, "is not a name"),
        ({"via": "ssh", "hosts": ["a"], "directory": "~me/x"}, "must be a path like"),
        ({"via": "ssh", "hosts": ["a"], "directory": "~/"}, "must be a path like"),
        ({"via": "ssh", "hosts": ["a"], "directory": "~/-x"}, "must be a path like"),
        ({"via": "slurm", "hosts": ["a"]}, "comes from the SLURM job"),
        ({"via": "slurm", "ports": "80-90"}, "is not a range"),
        ({"via": "slurm", "address": "core.example"}, "is not an IPv4 address"),
        ({"via": "slurm", "cores": 3}, "machines.cores: unknown key"),
    ],
)
def test_a_wrong_section_is_explained(workshop, machines, problem):
    problems = workshop.problems(grid(home(placement=1)), machines=machines)
    assert len(problems) == 1
    assert problem in problems[0]


def test_the_section_is_read(workshop):
    section = {"via": "ssh", "hosts": ["here", "me@sim1"], "ports": "23000-23009"}
    config = workshop.load(grid(home(placement=1)), machines=section).machines
    assert config.hosts == ("here", "me@sim1")
    assert config.ports == range(23000, 23010)
    config = workshop.load(grid(home(placement=1)), machines="slurm").machines
    assert config.via == "slurm"


def test_a_directory_takes_no_shell_variables(workshop):
    section = {"via": "ssh", "hosts": ["sim1"], "directory": "/scratch/$USER/gl"}
    with pytest.raises(ExperimentError, match="must be a path like"):
        workshop.load(grid(home(placement=1)), machines=section)


@pytest.mark.parametrize(
    ("given", "read"),
    [("~/my grid", "my grid"), ("~//x", "x"), ("/disk/x", "/disk/x"), ("x", "x")],
)
def test_a_directory_is_in_the_home_or_absolute(workshop, given, read):
    section = {"via": "ssh", "hosts": ["sim1"], "directory": given}
    config = workshop.load(grid(home(placement=1)), machines=section).machines
    assert config.directory == read


@pytest.fixture
def ssh(tmp_path, monkeypatch):
    """Stand in for ssh: run the command in the "home" of the host."""

    def write(start_up="", origin="10.0.0.1 5 10.0.0.2 22"):
        script = tmp_path / "ssh"
        script.write_text(
            f"#!/usr/bin/env bash\n{start_up}\nexport SSH_CONNECTION='{origin}'\n"
            f'cd "{tmp_path}" && exec sh -c "${{@: -1}}"\n'
        )
        script.chmod(0o755)

    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return write


def test_an_ssh_host_tells_its_directory_and_our_address(ssh, tmp_path):
    ssh()
    host = SshHost("sim1", "my grid", None)
    assert host.core_address == "10.0.0.1"
    assert host._base == str(tmp_path / "my grid")
    ssh(origin="UNKNOWN 65535 UNKNOWN 65535")
    with pytest.raises(RunError, match=r"set machines\.address"):
        SshHost("sim1", "my grid", None)
    assert SshHost("sim1", "my grid", "10.0.0.9").core_address == "10.0.0.9"


def test_a_shell_that_prints_when_it_starts_is_named(ssh):
    ssh(start_up="echo Welcome to sim1")
    with pytest.raises(RunError, match=r"prints text .*'Welcome to sim1'.*bashrc"):
        SshHost("sim1", ".gridlock", None)


def test_ports_come_from_the_allowed_range():
    free = _free_ports(3, range(23000, 23200))
    assert len(free) == 3
    assert free.start >= 23000
    with pytest.raises(RunError, match=r"needs 12 ports, but .* allows 10"):
        _free_ports(12, range(23000, 23010))


def test_the_ports_of_a_run_that_just_ended_are_free():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            # Who closes first keeps the port in TIME_WAIT.
            server.accept()[0].close()
            client.recv(1)
        with pytest.raises(RunError, match="found no 1 free ports"):
            _free_ports(1, range(port, port + 1))
    with pytest.raises(OSError, match="in use"), socket.socket() as strict:
        strict.bind(("127.0.0.1", port))
    assert _free_ports(1, range(port, port + 1)).start == port


def test_the_only_gap_in_a_range_is_found(monkeypatch):
    monkeypatch.setattr(fleet, "_is_free", lambda port: port in (23500, 23501, 23900))
    assert _free_ports(2, range(23000, 24000)) == range(23500, 23502)


def test_the_network_test_needs_both_directions():
    core, own = _free_ports(2, range(23200, 23400))
    with _answering(core):
        assert check("127.0.0.1", core, [own]) is None
    assert "refused" in check("127.0.0.1", core, [own])
    # Somebody who accepts but cannot connect back, like behind a firewall.
    with socket.create_server(("", core)) as silent:
        threading.Thread(target=silent.accept, daemon=True).start()
        problem = check("127.0.0.1", core, [own], timeout_s=0.3)
        assert "in one of the directions" in problem


def test_the_network_test_tries_every_port_of_a_machine():
    core, *own = _free_ports(4, range(23200, 23400))
    with _answering(core), socket.create_server(("127.0.0.1", own[1])):
        problem = check("127.0.0.1", core, own)
        assert f"cannot listen on port {own[1]} of 127.0.0.1" in problem


def test_the_network_test_names_a_port_taken_on_a_machine(workshop, tmp_path):
    processes = workshop.plan(grid(home(placement=[1, 2]))).processes
    machine = Local(workshop.python_for)
    machine.install([process.manifest for process in processes], tmp_path)
    places = {process.name: machine for process in processes}
    ports = _free_ports(2 + len(processes), range(23200, 23400))
    _check_network(processes, places, ports)
    with (
        socket.create_server(("127.0.0.1", ports[2])),
        pytest.raises(RunError, match=f"cannot listen on port {ports[2]}"),
    ):
        _check_network(processes, places, ports)


def test_a_port_taken_at_the_core_is_named():
    with socket.create_server(("", 0)) as other:
        port = other.getsockname()[1]
        with pytest.raises(RunError, match=f"port {port} was taken"), _answering(port):
            pass


def test_the_network_test_leaves_the_port_to_the_broker():
    (core,) = _free_ports(1, range(23200, 23400))
    with _answering(core):
        pass
    socket.create_server(("", core)).close()
