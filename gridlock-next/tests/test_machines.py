"""Several machines: the experiment section, and the network test before a run."""

import runpy
import socket
import threading
from pathlib import Path

import pytest
from toys import grid, home

from gridlock.errors import RunError
from gridlock.machines.fleet import _answering, _free_ports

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


def test_ports_come_from_the_allowed_range():
    free = _free_ports(3, range(23000, 23200))
    assert len(free) == 3
    assert free.start >= 23000
    with pytest.raises(RunError, match=r"needs 12 ports, but .* allows 10"):
        _free_ports(12, range(23000, 23010))


def test_the_network_test_needs_both_directions():
    core, own = _free_ports(2, range(23200, 23400))
    with _answering(core):
        assert check("127.0.0.1", core, own) is None
    assert "refused" in check("127.0.0.1", core, own)
    # Somebody who accepts but cannot connect back, like behind a firewall.
    with socket.create_server(("", core)) as silent:
        threading.Thread(target=silent.accept, daemon=True).start()
        problem = check("127.0.0.1", core, own, timeout_s=0.3)
        assert "in one of the directions" in problem


def test_the_network_test_leaves_the_port_to_the_broker():
    (core,) = _free_ports(1, range(23200, 23400))
    with _answering(core):
        pass
    socket.create_server(("", core)).close()
