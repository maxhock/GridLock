"""Whole runs with real processes: results, failures and cleaning up."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest
from toys import SIMULATORS, battery, ems, grid, home, net

import gridlock.cli
from gridlock.environments import child_environment, python_in, sync
from gridlock.errors import RunError
from gridlock.results import create_run_dir
from gridlock.runner import _TRACEBACK, _Child


@pytest.fixture
def gridlock_command(workshop, monkeypatch):
    """Run the command line with the toys instead of the real simulators."""
    monkeypatch.setattr(gridlock.cli, "SIMULATORS", SIMULATORS)
    monkeypatch.setattr(gridlock.cli, "Environments", lambda: workshop.python_for)

    def call(*arguments):
        runs = ["--runs-dir", str(workshop.folder / "runs")]
        extra = runs if arguments[0] == "run" else []
        return gridlock.cli.main([*map(str, arguments), *extra])

    return call


def toy_command(workshop):
    """Return the same as a command, to be run as a process of its own."""
    python = str(workshop.python_for(None))
    code = (
        "import sys, gridlock.cli as cli; from pathlib import Path;"
        f"cli.SIMULATORS = Path({str(SIMULATORS)!r});"
        f"cli.Environments = lambda: lambda manifest: Path({python!r});"
        "sys.exit(cli.main(sys.argv[1:]))"
    )
    return [sys.executable, "-c", code]


def the_run(workshop):
    (path,) = (workshop.folder / "runs").iterdir()
    return path


def bomb(how):
    return {"id": "bomb", "type": "toy-bomb", "config": {"how": how}, "placement": 3}


def experiment(workshop, **top):
    workshop.file("mv.json", net({7: 0.4, 8: 0.4}, slacks=[20]))
    rows = "".join(f"{1800 * i},{1000 + 100 * i}\n" for i in range(20))
    workshop.file("p.csv", "time,power_w\n" + rows)
    return workshop.write(
        grid(
            grid(
                home(
                    battery(),
                    ems("battery"),
                    placement=[1, 2],
                    power=None,
                    config={"profile": "p.csv"},
                ),
                home(id="plain", placement=3),
                placement="fill",
            ),
            id="mv",
            file="mv.json",
        ),
        **top,
    )


def test_a_run_from_file_to_summary(workshop, gridlock_command, capsys):
    path = experiment(workshop)
    assert gridlock_command("run", path) == 0
    run_dir = the_run(workshop)
    assert (run_dir / "experiment.yaml").read_bytes() == path.read_bytes()
    record = json.loads((run_dir / "run.json").read_text())
    assert record["status"] == "completed"
    assert record["clock"] == {
        "start": "2023-01-01T00:00:00",
        "step_s": 3600,
        "steps": 4,
    }
    assert record["simulators"]["toy-grid"] == "none"

    table = pd.read_parquet(run_dir / "results.parquet")
    assert list(table.columns) == ["time", "instance", "quantity", "value"]
    values = table.set_index(["time", "instance", "quantity"])["value"].unstack([1, 2])
    assert list(values.index.hour) == [0, 1, 2, 3]
    # Power is conserved from the homes to the top.
    lv = [f"mv/lv_{i}" for i in (7, 8)]
    for name in lv:
        below = [c for c in values if c[0].startswith(f"{name}/") and c[1] == "p_w"]
        assert len(below) == 5
        pd.testing.assert_series_equal(
            values[below].sum(axis=1), values[name, "p_w"], check_names=False, atol=0.5
        )
    total = values[[(name, "p_w") for name in lv]].sum(axis=1)
    pd.testing.assert_series_equal(
        total, values["mv", "p_w"], check_names=False, atol=0.5
    )
    # Voltages agree over both grid levels, and the homes saw them.
    vm = 1 - values["mv", "p_w"] / 1e6 - values["mv/lv_7", "p_w"] / 1e6
    assert values["mv/lv_7", "load_3/vm_pu"].to_numpy() == pytest.approx(vm, abs=5e-6)
    plain = values["mv/lv_7/plain_3", "p_w"].to_numpy()
    assert plain == pytest.approx(1000 * vm**2, abs=0.2)
    # The battery carries the home's mean power of the hour until it is empty.
    power = values["mv/lv_7/home_1/battery", "p_w"].to_numpy()
    assert power == pytest.approx([-1050, -950, 0, 0])
    assert values["mv/lv_7/home_1/battery", "energy_wh"].iloc[-1] == 0

    output = capsys.readouterr().out
    assert "step 4/4" in output
    peak = values["mv", "p_w"].max() / 1000
    assert f"mv: peak {peak:.2f} kW at 2023-01-01T03:00:00" in output
    assert f"energy {values['mv', 'p_w'].sum() / 1000:.2f} kWh" in output
    assert "lowest voltage" in output
    assert "worst line loading %" in output
    assert gridlock_command("summary", run_dir) == 0


def test_results_do_not_depend_on_the_number_of_processes(workshop, gridlock_command):
    tables = []
    for processes in ({}, {"toy-home": 3, "toy-grid": 2, "toy-battery": 2}):
        path = experiment(workshop, processes=processes)
        assert gridlock_command("run", path) == 0
        run_dir = the_run(workshop)
        tables.append(pd.read_parquet(run_dir / "results.parquet"))
        assert len(list((run_dir / "logs").iterdir())) == 5 + 4 * bool(processes)
        shutil.rmtree(run_dir)
    pd.testing.assert_frame_equal(*tables, check_exact=True)


@pytest.mark.parametrize(
    ("how", "messages"),
    [
        ("raise", ["process toy-bomb-0 exited with 1", "ValueError: the fuse blew"]),
        ("die", ["process toy-bomb-0 was killed by signal 9"]),
        ("never-join", ["process toy-bomb-0 exited with 1", "no licence"]),
    ],
)
def test_the_process_that_failed_is_named(
    workshop, gridlock_command, capsys, how, messages
):
    path = workshop.write(grid(home(placement=[1, 2]), bomb(how)))
    started = time.monotonic()
    assert gridlock_command("run", path) == 1
    assert time.monotonic() - started < 15
    error = capsys.readouterr().err
    for message in messages:
        assert message in error
    assert "Traceback" not in error or how == "raise"
    record = json.loads((the_run(workshop) / "run.json").read_text())
    assert record["status"] == "failed"
    assert messages[0] in record["error"]
    assert not running(workshop)


def running(workshop):
    """Return the command lines of processes that still work on this test's run."""
    listing = subprocess.run(
        ["ps", "-wweo", "pid,args"], capture_output=True, text=True
    )
    return [
        line
        for line in listing.stdout.splitlines()
        if str(workshop.folder) in line and "gridlock_sdk" in line
    ]


def test_a_timeout_stops_everything(workshop, gridlock_command, capsys):
    path = workshop.write(grid(home(placement=1), bomb("hang")))
    assert gridlock_command("run", path, "--timeout", 4) == 1
    message = "stopped after the timeout of 4 s with 1 of 4 steps done"
    assert message in capsys.readouterr().err
    assert not running(workshop)


@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_leaves_no_process_behind(workshop, stop):
    path = workshop.write(grid(home(placement=1), bomb("hang")))
    runs = workshop.folder / "runs"
    process = subprocess.Popen(
        [*toy_command(workshop), "run", str(path), "--runs-dir", str(runs)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    for line in process.stdout:
        if line.startswith("step 1/4"):
            break
    assert running(workshop)
    os.kill(process.pid, stop)
    assert "Interrupted" in process.communicate(timeout=20)[1]
    assert process.returncode == 130
    assert not running(workshop)
    record = json.loads((the_run(workshop) / "run.json").read_text())
    assert record["status"] == "aborted"


def test_two_runs_at_once(workshop):
    path = workshop.write(grid(home(placement=[1, 2, 3])))
    command = [*toy_command(workshop), "run", str(path)]
    command += ["--runs-dir", str(workshop.folder / "runs")]
    with ThreadPoolExecutor() as pool:
        codes = list(
            pool.map(lambda _: subprocess.run(command, timeout=40).returncode, range(2))
        )
    assert codes == [0, 0]
    assert len(list((workshop.folder / "runs").iterdir())) == 2


def test_the_name_of_a_run_is_unique_in_every_directory(tmp_path):
    # They share a results database, and often start in the same second.
    names = {create_run_dir(tmp_path / str(i), "toy").name for i in range(20)}
    assert len(names) == 20


def test_a_run_goes_on_when_nobody_reads_its_output(workshop):
    path = workshop.write(grid(home(placement=1)))
    runs = workshop.folder / "runs"
    process = subprocess.Popen(
        [*toy_command(workshop), "run", str(path), "--runs-dir", str(runs)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdout.readline().startswith(b"Preparing")
    process.stdout.close()
    assert process.stderr.read() == b""
    assert process.wait(timeout=20) == 0
    record = json.loads((the_run(workshop) / "run.json").read_text())
    assert record["status"] == "completed"


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_a_full_disk_is_an_error_but_does_not_stop_a_run(workshop):
    path = workshop.write(grid(home(placement=1)))
    runs = str(workshop.folder / "runs")

    def code(*arguments):
        with open("/dev/full", "w") as full:
            command = [*toy_command(workshop), *arguments]
            return subprocess.run(command, stdout=full, check=False).returncode

    assert code("run", str(path), "--runs-dir", runs) == 0
    assert code("summary", str(the_run(workshop))) == 1


def test_a_run_needs_no_output_at_all(workshop):
    path = workshop.write(grid(home(placement=1)))
    runs = str(workshop.folder / "runs")
    command = [*toy_command(workshop), "run", str(path), "--runs-dir", runs]
    closed = ["sh", "-c", 'exec "$@" >&-', "sh", *command]
    assert subprocess.run(closed, check=False).returncode == 0


def test_a_port_that_is_taken_is_the_cause_of_a_failure(tmp_path):
    def child(name, log):
        (tmp_path / name).write_text(log)
        return _Child(name, "sim1", None, tmp_path / name)

    lost = f"{_TRACEBACK}\nhelics.capi.HelicsException: [-5] lost\n"
    taken = "Unable to bind zmq pull socket giving up tcp://10.77.0.2:24102\n"
    assert not child("a", lost).is_cause()
    assert child("b", taken + lost).is_cause()


def test_check_prepares_every_environment_of_the_experiment(
    workshop, gridlock_command, monkeypatch
):
    synced = set()

    def python_for(manifest):
        synced.add(manifest.type)
        return workshop.python_for(manifest)

    monkeypatch.setattr(gridlock.cli, "Environments", lambda: python_for)
    path = workshop.write(grid(home(battery(), placement=1)))
    assert gridlock_command("plan", path) == 0
    assert synced == {"toy-grid"}
    assert gridlock_command("check", path) == 0
    assert synced == {"toy-grid", "toy-home", "toy-battery"}
    synced.clear()
    section = {"via": "ssh", "hosts": ["sim1"]}
    path = workshop.write(grid(home(placement=1)), machines=section)
    assert gridlock_command("check", path) == 0
    assert synced == {"toy-grid"}  # the rest is installed on the host


def test_a_bad_experiment_leaves_nothing_behind(workshop, gridlock_command, capsys):
    path = workshop.write(grid(home(placement=[1, 9]), battery(placement=1)))
    for command in ("run", "check", "plan"):
        assert gridlock_command(command, path) == 2
        error = capsys.readouterr().err
        assert "2 problems found:" in error
        assert "lv/home: " in error
        assert "lv/battery: load 1 is already taken by 'home'" in error
    assert not list((workshop.folder / "runs").iterdir())


def test_plan_shows_the_tree(workshop, gridlock_command, capsys):
    path = experiment(workshop, processes={"toy-home": 2})
    assert gridlock_command("check", path) == 0
    assert "is valid: 17 instances" in capsys.readouterr().out
    assert gridlock_command("plan", path) == 0
    output = capsys.readouterr().out
    assert "4 steps of 3600 s" in output
    assert "    home_1 (toy-home) on load 1\n      battery (toy-battery)\n" in output
    assert "  toy-home-1: 3 instance(s)" in output
    path = workshop.write(grid(home(placement=2)))
    assert gridlock_command("plan", path) == 0
    assert "loads without a child (0 W): 1, 3" in capsys.readouterr().out


def test_simulators_lists_types_and_their_config(gridlock_command, capsys):
    assert gridlock_command("simulators") == 0
    output = capsys.readouterr().out
    assert "toy-battery (device, controllable, none)" in output
    assert "capacity: quantity in Wh, required, min 0" in output
    assert "one of file, network, infdb, folder" in output
    assert "profile: series with power_w [W], gain [dimensionless]?" in output


def test_sync(gridlock_command, capsys):
    assert gridlock_command("sync", "toy-grid") == 0
    assert "toy-grid: " in capsys.readouterr().out
    assert gridlock_command("sync", "pv") == 2


def test_summary_of_something_else(gridlock_command, workshop, capsys):
    assert gridlock_command("summary", workshop.data) == 2
    assert "is not a run directory" in capsys.readouterr().err


def test_a_simulator_without_a_lock_file_cannot_be_synced(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "1"\nrequires-python = ">=3.11"\n'
    )
    with pytest.raises(RunError, match="cannot create the environment"):
        sync(tmp_path)


def test_a_simulator_sees_nothing_of_our_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("VIRTUAL_ENV", "/ours")
    monkeypatch.setenv("PYTHONPATH", "/ours")
    environment = child_environment()
    assert not environment.keys() & {"VIRTUAL_ENV", "PYTHONPATH"}
    assert environment["OMP_NUM_THREADS"] == "1"
    monkeypatch.setattr(sys, "platform", "win32")
    assert python_in(tmp_path) == tmp_path / ".venv/Scripts/python.exe"
