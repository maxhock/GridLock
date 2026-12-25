"""Whole runs of the shipped experiments with the real simulators."""

import json
import os
import subprocess
from pathlib import Path

import pandas as pd
import pytest
import yaml

import gridlock.cli
from gridlock.environments import child_environment, python_in

ROOT = Path(__file__).parents[1]
MERGED_NET = Path(__file__).with_name("merged_net.py")

pytestmark = pytest.mark.e2e


def run(name, folder, **changes):
    """Run a shipped experiment with some top-level keys changed; return its folder."""
    experiment = yaml.safe_load((ROOT / "experiments" / f"{name}.yaml").read_text())
    folder.mkdir()
    path = folder / "experiment.yaml"
    path.write_text(yaml.safe_dump(experiment | changes, sort_keys=False))
    assert gridlock.cli.main(["run", str(path), "--runs-dir", str(folder)]) == 0
    (run_dir,) = folder.glob(f"{name}_*")
    return run_dir


def results(run_dir):
    return pd.read_parquet(run_dir / "results.parquet")


def wide(run_dir):
    """Return the results with one column for each (quantity, instance)."""
    return results(run_dir).pivot(
        index="time", columns=["quantity", "instance"], values="value"
    )


@pytest.fixture(scope="module")
def evening(tmp_path_factory):
    """Three voltage levels while the sun sets and the evening peak builds up."""
    window = {"start": "2023-05-15T15:00", "duration": "6h"}
    folder = tmp_path_factory.mktemp("evening")
    return lambda name, **more: run("hv-mv-lv", folder / name, **window, **more)


@pytest.fixture(scope="module")
def first(evening):
    return evening("first")


def test_coupled_grids_equal_one_merged_net(first, tmp_path):
    table = results(first)
    table["step"] = table["time"].rank(method="dense").astype(int) - 1
    powers = table[table["quantity"].isin(["p_w", "q_var"])].pivot(
        index=["step", "instance"], columns="quantity", values="value"
    )
    powers.to_csv(tmp_path / "powers.csv")
    subprocess.run(
        [
            python_in(ROOT / "simulators/pandapower_grid"),
            *(MERGED_NET, first, tmp_path / "powers.csv", tmp_path / "merged.csv"),
        ],
        env=child_environment(),
        check=True,
    )
    merged = pd.read_csv(tmp_path / "merged.csv", keep_default_na=False)
    is_voltage = merged["quantity"] != "p_w"
    keys = ["step", "instance", "quantity"]
    voltages = merged[is_voltage].merge(table, on=keys, suffixes=("_merged", ""))
    assert len(voltages) == is_voltage.sum() == 24 * (4 + 8 + 2 * 12 + 15)
    # Voltages are passed on when they move by 1e-6 pu, on two grid levels.
    assert (voltages.value - voltages.value_merged).abs().max() < 2e-6
    top = powers["p_w"].xs("hv", level="instance").to_numpy()
    # Powers are passed on when they move by 1 W; the top grid carries 80 MW.
    assert top == pytest.approx(merged[~is_voltage]["value"].to_numpy(), abs=10)


def test_a_run_can_be_repeated_exactly(first, evening):
    again = results(evening("again"))
    pd.testing.assert_frame_equal(results(first), again, check_exact=True)


def test_the_number_of_processes_does_not_change_results(first, evening):
    split = evening("split", processes={"grid": 2, "load": 3, "hems": 2, "house": 4})
    assert len(list((split / "logs").iterdir())) > len(list((first / "logs").iterdir()))
    pd.testing.assert_frame_equal(results(first), results(split), check_exact=True)


def check_balance(run_dir, tolerance):
    """Check that every grid draws what stands on its loads, plus its losses."""
    values = wide(run_dir)
    power, grids = values["p_w"], [*values["losses_w"]]
    for grid in grids:
        below = [i for i in power if i.startswith(f"{grid}/")]
        nested = [f"{g}/" for g in grids if g in below]
        direct = [i for i in below if not i.startswith(tuple(nested))]
        total = power[direct].sum(axis=1) + values["losses_w", grid]
        assert power[grid].to_numpy() == pytest.approx(total.to_numpy(), abs=tolerance)
    voltages = values.loc[:, [c for c in values if c[0].endswith("vm_pu")]]
    assert voltages.min().min() > 0.95
    assert voltages.max().max() < 1.05


def test_a_home_with_pv_and_battery_is_one_load(first):
    check_balance(first, tolerance=3)
    power = wide(first)["p_w"]
    home = "hv/mv_2/village_6/home_0"
    pv, battery = power[f"{home}/pv"], power[f"{home}/battery"]
    assert pv.iloc[0] < -500
    assert pv.max() == pv.iloc[-1] == 0  # after sunset
    # Import costs most in the evening, so the battery carries the home by then.
    dear = power.loc["2023-05-15T19:00":"2023-05-15T19:45"]
    assert (dear[f"{home}/battery"] < 0).all()
    net = dear[[home, f"{home}/pv", f"{home}/battery"]].sum(axis=1)
    assert net.to_numpy() == pytest.approx(0, abs=1)
    assert battery.abs().max() <= 5000


@pytest.mark.parametrize("name", ["local-grid", "homes", "dwelling", "district-files"])
def test_shipped_experiments_run(name, tmp_path):
    run_dir = run(name, tmp_path / name, duration="2h")
    check_balance(run_dir, tolerance=0.5)
    assert len(wide(run_dir)) == 8


SSH = """#!/usr/bin/env bash
# Stands in for ssh: ends options, picks the host, runs the command in its "home".
host="${@: -2:1}" command="${@: -1}"
export HOME="$HOSTS/$host" SSH_CONNECTION="127.0.0.1 1 127.0.0.1 22"
mkdir -p "$HOME" && cd "$HOME" && exec sh -c "$command"
"""
SRUN = """#!/usr/bin/env bash
while [[ "$1" == --* ]]; do shift; done
exec "$@"
"""
SCONTROL = """#!/usr/bin/env bash
if [[ "$2" == hostnames ]]; then printf 'n1\\nn2\\n'; else echo "NodeAddr=127.0.0.1"; fi
"""


@pytest.fixture
def commands(tmp_path, monkeypatch):
    """Stand-ins for ssh and SLURM; docs/machines.md tells what was tried for real."""
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, script in (("ssh", SSH), ("srun", SRUN), ("scontrol", SCONTROL)):
        (folder / name).write_text(script)
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("HOSTS", str(tmp_path / "hosts"))
    # The "hosts" have a home of their own, but may use what uv has here.
    for variable, kind in (
        ("UV_CACHE_DIR", "cache"),
        ("UV_PYTHON_INSTALL_DIR", "python"),
    ):
        found = subprocess.run(["uv", kind, "dir"], capture_output=True, text=True)
        monkeypatch.setenv(variable, found.stdout.strip())
    monkeypatch.setenv("SLURM_JOB_ID", "1")
    monkeypatch.setenv("SLURM_JOB_NODELIST", "n[1-2]")
    return tmp_path / "hosts"


def test_several_machines_give_the_same_results(tmp_path, commands):
    alone = results(run("local-grid", tmp_path / "alone", duration="3h"))
    ssh = {"via": "ssh", "hosts": ["here", "sim1", "sim2"]}
    for name, machines in (("ssh", ssh), ("slurm", "slurm")):
        folder = tmp_path / name
        run_dir = run("local-grid", folder, duration="3h", machines=machines)
        pd.testing.assert_frame_equal(alone, results(run_dir), check_exact=True)
        places = json.loads((run_dir / "run.json").read_text())["machines"]
        assert len(set(places.values())) == (3 if name == "ssh" else 2)
    for host in ("sim1", "sim2"):
        assert list((commands / host / ".gridlock/code").iterdir())
        assert not list((commands / host / ".gridlock/runs").iterdir())
