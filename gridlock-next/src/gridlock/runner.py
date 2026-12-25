"""Starts the processes of a run, watches them and stops them together."""

import contextlib
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from gridlock.broker import broker
from gridlock.errors import RunError
from gridlock.machines.fleet import Fleet
from gridlock.wiring import Process, spec_file

Progress = Callable[[int, int], None]
"""Called with the number of finished steps and of all steps."""

_POLL_S = 0.1
_STOP_S = 5.0
# How long the processes that only noticed a failure may be ahead of its cause.
_CAUSE_S = 5.0
_LOG_TAIL = 40
_STEP = re.compile(r"\bstep (\d+)/(\d+):")
_TRACEBACK = "Traceback (most recent call last)"
# HELICS logs this and then fails like after a lost connection.
_PORT_TAKEN = "Unable to bind"
_FOLLOW_UP = re.compile(r"Helics\w*(Exception|Error)|another process has left the run")

_CONNECTION_LOST = (
    "the processes lost each other, but none failed by itself: a machine or the "
    "network between them may be down. First to notice: "
)


@dataclass
class _Child:
    name: str
    machine: str
    popen: "subprocess.Popen[bytes]"
    log: Path

    @property
    def failed(self) -> bool:
        return self.popen.poll() not in (None, 0)

    def is_cause(self) -> bool:
        """Tell an own failure from one HELICS passed on from another process."""
        text = self._text()
        if _PORT_TAKEN in text:
            return True
        _, found, traceback = text.rpartition(_TRACEBACK)
        if not found:
            return True
        # HELICS writes its own lines into the log, also into the middle of a traceback.
        flush_left = [ln for ln in traceback.splitlines() if ln and not ln[0].isspace()]
        return not any(_FOLLOW_UP.search(line) for line in flush_left)

    def describe(self) -> str:
        """Return the exit code and the end of the log."""
        tail = "\n".join(self._text().splitlines()[-_LOG_TAIL:])
        code = self.popen.returncode
        reason = f"was killed by signal {-code}" if code < 0 else f"exited with {code}"
        where = "" if self.machine == "local" else f" on {self.machine}"
        return f"process {self.name}{where} {reason}; end of {self.log}:\n{tail}"

    def _text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")


def run_processes(
    processes: Sequence[Process],
    fleet: Fleet,
    run_dir: Path,
    timeout_s: float | None = None,
    progress: Progress = lambda done, total: None,
) -> None:
    """Run all processes to their end, or raise naming the one that failed first."""
    for name in ("logs", "results"):
        (run_dir / name).mkdir()
    children: list[_Child] = []
    with broker(len(processes), fleet.ports[0], fleet.several):
        try:
            for index, process in enumerate(processes):
                children.append(_start(process, fleet, fleet.port(index), run_dir))
            _supervise(children, timeout_s, progress)
        finally:
            _stop(children)


def _start(process: Process, fleet: Fleet, port: int, run_dir: Path) -> _Child:
    machine = fleet.places[process.name]
    log = run_dir / "logs" / f"{process.name}.log"
    broker = f"{machine.core_address}:{fleet.ports[0]}"
    arguments = ["-m", "gridlock_sdk", machine.path(spec_file(process.name))]
    arguments += ["--broker", broker, "--port", str(port), "--exit-with-stdin"]
    results = run_dir / "results" / f"{process.name}.csv"
    with results.open("wb") as stdout, log.open("wb") as stderr:
        popen = machine.start(process.manifest, arguments, stdout, stderr)
    return _Child(process.name, machine.name, popen, log)


def _supervise(
    children: list[_Child], timeout_s: float | None, progress: Progress
) -> None:
    started = time.monotonic()
    done = total = 0
    # Every process takes every step at the same time, so one log tells the progress.
    with children[0].log.open(encoding="utf-8", errors="replace") as log:
        while any(child.popen.poll() is None for child in children):
            if any(child.failed for child in children):
                break
            if timeout_s is not None and time.monotonic() - started > timeout_s:
                raise RunError(
                    f"stopped after the timeout of {timeout_s:g} s with {done} of "
                    f"{total or 'all'} steps done; logs are in {children[0].log.parent}"
                )
            finished, of = _last_step(log)
            if finished > done:
                done, total = finished, of
                progress(done, total)
            time.sleep(_POLL_S)
        finished, of = _last_step(log)
        if finished > done:
            progress(finished, of)
    if any(child.failed for child in children):
        cause = _find_cause(children)
        lost = "" if cause.is_cause() else _CONNECTION_LOST
        raise RunError(lost + cause.describe())


def _last_step(log: TextIO) -> tuple[int, int]:
    """Return the last step reported in what was added to the log."""
    steps = _STEP.findall(log.read())
    return (int(steps[-1][0]), int(steps[-1][1])) if steps else (0, 0)


def _find_cause(children: list[_Child]) -> _Child:
    """Return the process that failed on its own, giving it time to finish its log."""
    deadline = time.monotonic() + _CAUSE_S
    while True:
        running = any(child.popen.poll() is None for child in children)
        failed = [child for child in children if child.failed]
        causes = [child for child in failed if child.is_cause()]
        if causes or not running or time.monotonic() > deadline:
            return (causes or failed)[0]
        time.sleep(_POLL_S)


def _stop(children: list[_Child]) -> None:
    """End every process that still runs."""
    running = [child.popen for child in children if child.popen.poll() is None]
    for popen in running:
        popen.terminate()
    deadline = time.monotonic() + _STOP_S
    for popen in running:
        try:
            popen.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            popen.kill()
            popen.wait()
    for child in children:
        if child.popen.stdin:
            with contextlib.suppress(OSError):
                child.popen.stdin.close()
