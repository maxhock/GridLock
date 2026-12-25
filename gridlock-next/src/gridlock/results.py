"""The run directory: provenance, merged results and their summary."""

import json
import secrets
import subprocess
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv
import pyarrow.parquet as pq

from gridlock.clock import Clock
from gridlock.errors import ExperimentError, RunError
from gridlock.prepare import Plan

RESULTS = "results.parquet"
RUN_FILE = "run.json"
_VOLTAGE = r"(?:^|[/_])vm_pu$"
_LOADING = "loading_percent"


def create_run_dir(runs: Path, name: str) -> Path:
    """Create a new directory whose name no other run has, wherever that one is."""
    runs.mkdir(parents=True, exist_ok=True)
    # The name is the run's key in the results database, which other computers and
    # other runs directories share; the time alone would mix the rows of two runs.
    unique = f"{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(3)}"
    path = runs.resolve() / f"{name}_{unique}"
    path.mkdir()
    return path


class RunRecord:
    """`run.json`: what ran, from which code, and how it ended."""

    def __init__(self, run_dir: Path, plan: Plan) -> None:
        """Write the record of a run that is about to start."""
        clock = plan.experiment.clock
        self._path = run_dir / RUN_FILE
        self._content: dict[str, Any] = {
            "name": plan.experiment.name,
            "experiment": str(plan.experiment.path),
            "status": "running",
            "started": _now(),
            "git": _git_state(),
            "clock": {
                "start": clock.start.isoformat(),
                "step_s": clock.step_s,
                "steps": clock.steps,
            },
            "simulators": {
                type_: manifest.engine
                for type_, manifest in sorted(plan.experiment.manifests().items())
            },
            "processes": {p.name: len(p.instances) for p in plan.processes},
        }
        self._write()

    def place(self, machines: Mapping[str, str]) -> None:
        """Record the machine of every process."""
        self._content["machines"] = dict(machines)
        self._write()

    def finish(self, status: str, error: str | None = None) -> None:
        """Record how the run ended: completed, failed or aborted."""
        self._content |= {"status": status, "finished": _now()}
        if error:
            self._content["error"] = error
        self._write()

    def _write(self) -> None:
        # Replaced in one go: the live export may be reading it.
        draft = self._path.with_suffix(".tmp")
        draft.write_text(json.dumps(self._content, indent=2), encoding="utf-8")
        draft.replace(self._path)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _git_state() -> dict[str, Any] | None:
    """Return commit and cleanness of the code that runs, None outside a clone."""

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", *arguments],
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    try:
        return {
            "commit": git("rev-parse", "HEAD"),
            "modified": bool(git("status", "--porcelain")),
        }
    except (OSError, subprocess.CalledProcessError):
        return None


def merge_results(run_dir: Path, clock: Clock) -> Path:
    """Join the CSV of every process into one table, sorted by time and instance.

    The order does not depend on how instances were spread over processes.
    """
    files = sorted((run_dir / "results").glob("*.csv"))
    for file in files:
        _check_complete(file, clock.steps)
    types = {
        "step": pa.int64(),
        "instance": pa.string(),
        "quantity": pa.string(),
        "value": pa.float64(),
    }
    options = pyarrow.csv.ConvertOptions(column_types=types, strings_can_be_null=False)
    table = pa.concat_tables(
        pyarrow.csv.read_csv(file, convert_options=options) for file in files
    ).sort_by([(key, "ascending") for key in ("step", "instance", "quantity")])
    times = pa.array(
        [clock.time(step) for step in range(clock.steps)], pa.timestamp("us")
    )
    table = table.set_column(0, "time", pc.take(times, table["step"]))
    path = run_dir / RESULTS
    pq.write_table(table, path)
    return path


def _check_complete(file: Path, steps: int) -> None:
    """Refuse results that lost their end on the way from another machine."""
    with file.open("rb") as handle:
        handle.seek(max(0, file.stat().st_size - 4096))
        end = handle.read()
    last = end.splitlines()[-1] if end else b""
    if not end.endswith(b"\n") or not last.startswith(f"{steps - 1},".encode()):
        raise RunError(f"{file} does not reach the last step, {steps - 1}")


def summarize(run_dir: Path) -> Iterator[str]:
    """Yield the lines of a run's summary."""
    record = _read_record(run_dir)
    path = run_dir / RESULTS
    if not path.exists():
        raise RunError(f"{run_dir} has no {RESULTS}; the run is {record['status']}")
    # Not pandas.read_parquet: its scanner may still free Python objects on another
    # thread when the program ends, which aborts about one run in 500 (pyarrow 22).
    table = pq.ParquetFile(path).read().to_pandas()
    step_h = record["clock"]["step_s"] / 3600
    yield f"{record['name']}: {record['status']}, {record['clock']['steps']} steps"
    voltages = table[table["quantity"].str.contains(_VOLTAGE)]
    if len(voltages):
        yield f"  lowest voltage   {_extreme(voltages, largest=False)}"
        yield f"  highest voltage  {_extreme(voltages, largest=True)}"
    powers = table[(table["quantity"] == "p_w") & ~table["instance"].str.contains("/")]
    for name, power in powers.groupby("instance"):
        peak = power.iloc[int(power["value"].abs().argmax())]
        energy = power["value"].sum() * step_h / 1000
        yield (
            f"  {name}: peak {peak['value'] / 1000:.2f} kW at "
            f"{peak['time'].isoformat()}, energy {energy:.2f} kWh"
        )
    for branch in ("line", "trafo"):
        loadings = table[table["quantity"].str.contains(f"{branch}.*{_LOADING}")]
        if len(loadings):
            yield f"  worst {branch} loading %  {_extreme(loadings, largest=True)}"


def _read_record(run_dir: Path) -> Mapping[str, Any]:
    path = run_dir / RUN_FILE
    if not path.is_file():
        raise ExperimentError([f"{run_dir} is not a run directory (no {RUN_FILE})"])
    return json.loads(path.read_text(encoding="utf-8"))


def _extreme(table: pd.DataFrame, largest: bool) -> str:
    """Describe the row with the largest or smallest value."""
    values = table["value"]
    row = table.iloc[int(values.argmax() if largest else values.argmin())]
    where = f"{row['instance']} {row['quantity']}"
    return f"{row['value']:.4f} at {where}, {row['time'].isoformat()}"
