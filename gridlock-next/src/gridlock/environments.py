"""Each simulator's own Python environment, made from its lock file."""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from gridlock.errors import RunError
from gridlock.manifests import Manifest

PythonFinder = Callable[[Manifest], Path]
"""Returns the interpreter that runs a simulator."""

# Many processes share the cores already; a thread pool in each slows all of them.
_ONE_THREAD = (
    *("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"),
    *("NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMBA_NUM_THREADS"),
)
PROCESS_VARIABLES = dict.fromkeys(_ONE_THREAD, "1") | {
    "PYTHONUNBUFFERED": "1",
    # Tells where a solver library crashed the interpreter.
    "PYTHONFAULTHANDLER": "1",
}
"""What every simulator process gets, on any machine."""

# Set by `uv run gridlock` or a shell; they would leak our packages into a simulator.
_OURS = ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH", "PYTHONHOME")

# Access data of the databases only the core talks to.
_SECRETS = ("INFDB_", "GRIDLOCK_")


def child_environment() -> dict[str, str]:
    """Return the environment variables for a process of a simulator."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _OURS and not key.startswith(_SECRETS)
    }
    return env | PROCESS_VARIABLES


def python_in(project: Path) -> Path:
    """Return where uv puts a project's interpreter on this platform."""
    if sys.platform == "win32":
        return project / ".venv" / "Scripts" / "python.exe"
    return project / ".venv" / "bin" / "python"


def sync(project: Path) -> Path:
    """Bring a project's environment in line with its lock file; return its Python."""
    uv = shutil.which("uv")
    if uv is None:
        raise RunError("'uv' is not installed; see https://docs.astral.sh/uv/")
    # Inexact: a developer's test packages in the same environment stay.
    result = subprocess.run(
        [uv, "sync", "--frozen", "--no-dev", "--inexact", "--project", project],
        env=child_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    python = python_in(project)
    if result.returncode or not python.exists():
        raise RunError(f"cannot create the environment of {project}:\n{result.stdout}")
    return python


class Environments:
    """Finds each simulator's interpreter, syncing its environment on first use."""

    def __init__(self) -> None:
        """Start with nothing synced."""
        self._pythons: dict[str, Path] = {}

    def __call__(self, manifest: Manifest) -> Path:
        """Return the interpreter of a simulator."""
        if manifest.type not in self._pythons:
            self._pythons[manifest.type] = sync(manifest.folder)
        return self._pythons[manifest.type]
