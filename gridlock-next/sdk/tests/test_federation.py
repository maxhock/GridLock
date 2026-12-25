"""Real HELICS processes: convergence, determinism and failure."""

import json
import os
import subprocess
import sys
from pathlib import Path

import helics as h
import pytest

HERE = Path(__file__).parent


def run(tmp_path, port, consumer="toy:Consumer", max_rounds=60):
    clock = {"start": "2023-01-01T00:00:00", "step_s": 900, "steps": 5}
    names = ["a", "b", "grid"]
    procs = []
    broker = h.helicsCreateBroker("zmq", f"b{port}", f"-f 3 --port={port} --globaltime")
    tmp_path.mkdir(exist_ok=True)
    for name in names:
        if name == "grid":
            model = "toy:Source"
            inputs = {"p_w": ("double", True, ["a/p_w", "b/p_w"])}
            outputs = {"vm_pu": 1e-9}
        else:
            model = consumer
            inputs = {"vm_pu": ("double", False, ["grid/vm_pu"])}
            outputs = {"p_w": 1e-6}
        spec = {
            "process": name,
            "model": model,
            "clock": clock,
            "max_rounds": max_rounds,
            "peers": [n for n in names if n != name],
            "instances": [
                {
                    "name": name,
                    "config": {"p": 1000.0 if name == "a" else 2500.0},
                    "inputs": {
                        k: {"type": t, "wait": w, "sources": s}
                        for k, (t, w, s) in inputs.items()
                    },
                    "outputs": {
                        k: {"type": "double", "key": f"{name}/{k}", "tolerance": tol}
                        for k, tol in outputs.items()
                    },
                }
            ],
        }
        path = tmp_path / "spec" / f"{name}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(spec))
        ports = ["--broker", f"127.0.0.1:{port}", "--port", str(port + 2 + len(procs))]
        with (tmp_path / f"{name}.csv").open("w") as results:
            procs.append(
                subprocess.Popen(
                    [sys.executable, "-m", "gridlock_sdk", str(path), *ports],
                    env={**os.environ, "PYTHONPATH": str(HERE)},
                    stdout=results,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
    try:
        errors = [p.communicate(timeout=30)[1] for p in procs]
    finally:
        for p in procs:
            p.kill()
        h.helicsBrokerDestroy(broker)
    return [p.returncode for p in procs], "\n".join(errors)


def test_loop_converges_and_is_reproducible(tmp_path):
    outputs = []
    for i in range(2):
        codes, errors = run(tmp_path / str(i), 24610 + i * 10)
        assert codes == [0, 0, 0], errors
        outputs.append((tmp_path / str(i) / "grid.csv").read_bytes())
    assert outputs[0] == outputs[1]
    vm = 1.0
    for _ in range(100):
        vm = 1.02 - 2e-5 * 3500 * (1 + 0.05 / vm**2)
    rows = outputs[0].decode().split()[1:]
    assert len(rows) == 5
    for row in rows:
        assert float(row.split(",")[-1]) == pytest.approx(vm, abs=1e-8)


def test_helics_is_loaded_after_the_simulator():
    # Extensions such as JAX's crash when libhelics is in the process before them.
    code = "import sys, gridlock_sdk.host; assert 'helics' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_a_failing_model_fails_everyone(tmp_path):
    codes, errors = run(tmp_path, 24650, consumer="toy:Broken")
    assert all(codes)
    assert "boom" in errors


def test_no_convergence_is_an_error(tmp_path):
    codes, errors = run(tmp_path, 24660, consumer="toy:Restless", max_rounds=10)
    assert any(codes)
    assert "did not settle within 10 rounds" in errors
