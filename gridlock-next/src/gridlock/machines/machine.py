"""What the runner needs from a machine, and this computer as the simplest one."""

import subprocess
import sys
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import BinaryIO

from gridlock.environments import PythonFinder, child_environment
from gridlock.manifests import Manifest

Popen = subprocess.Popen[bytes]


class Machine(ABC):
    """A computer that can run simulators.

    Whatever the way there, a started process is a local child of ours: its stdout and
    stderr arrive while it runs, its exit code is the simulator's, and it ends when its
    stdin closes.
    """

    name: str
    core_address: str
    """Where a process on this machine finds the broker."""

    @abstractmethod
    def install(self, manifests: Sequence[Manifest], run_dir: Path) -> None:
        """Make the simulators and the run's input files available."""

    @abstractmethod
    def path(self, relative: str) -> str:
        """Return where a file of the run directory is on this machine."""

    @abstractmethod
    def start(
        self,
        manifest: Manifest,
        arguments: Sequence[str],
        stdout: BinaryIO,
        stderr: BinaryIO,
    ) -> Popen:
        """Run `python <arguments>` in a simulator's environment."""

    def close(self) -> None:  # noqa: B027 - most machines have nothing to clean up
        """Remove what `install` left for this run only."""


class Local(Machine):
    """The computer the core runs on."""

    def __init__(
        self, python_for: PythonFinder, name: str = "local", address: str = "127.0.0.1"
    ) -> None:
        """Use the environments of this checkout."""
        self.name = name
        self.core_address = address
        self._python_for = python_for

    def install(self, manifests: Sequence[Manifest], run_dir: Path) -> None:
        """Bring every environment up to date."""
        self._run_dir = run_dir
        self._pythons = {m.type: str(self._python_for(m)) for m in manifests}

    def path(self, relative: str) -> str:
        """Return the file in the run directory itself."""
        return str(self._run_dir / relative)

    def start(
        self,
        manifest: Manifest,
        arguments: Sequence[str],
        stdout: BinaryIO,
        stderr: BinaryIO,
    ) -> Popen:
        """Start the simulator directly."""
        command = [*self._prefix(), self._pythons[manifest.type], *arguments]
        return popen(
            command, stdout, stderr, cwd=manifest.folder, env=self._environment()
        )

    def _prefix(self) -> list[str]:
        return []

    def _environment(self) -> dict[str, str]:
        return child_environment()


def popen(
    command: Sequence[str],
    stdout: BinaryIO,
    stderr: BinaryIO,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Popen:
    """Start a process that Ctrl-C does not reach, holding on to its stdin."""
    return subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=stdout,
        stderr=stderr,
        # Ctrl-C in the terminal should reach only us; we stop the processes.
        start_new_session=sys.platform != "win32",
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
