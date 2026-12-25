"""Hosts reached with the system's `ssh`, so its configuration, keys and agent apply.

Nothing has to be installed on a host but `uv`; no disk is shared with it.
"""

import gzip
import hashlib
import io
import ipaddress
import shlex
import subprocess
import tarfile
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import BinaryIO

from gridlock.environments import PROCESS_VARIABLES
from gridlock.errors import RunError
from gridlock.machines.machine import Machine, Popen, popen
from gridlock.manifests import Manifest

SSH = [
    *("ssh", "-T"),
    # Nobody is there to type a password; and a dead connection must show.
    *("-o", "BatchMode=yes", "-o", "ConnectTimeout=20"),
    *("-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"),
]
_START_TIMEOUT_S = 60.0
_INPUTS = ("spec", "nets", "series", "files")
_NOT_CODE = {"__pycache__", "tests"}
# A shell without login often lacks the directories uv installs itself into.
_PATH = 'export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"'


class SshHost(Machine):
    """One host. Its simulators stay for the next run, a run's files do not."""

    def __init__(self, host: str, directory: str, address: str | None) -> None:
        """Connect once, to find the directory and the way back to the core."""
        self.name = host
        script = (
            f"mkdir -p {_q(directory)}/runs {_q(directory)}/code; cd {_q(directory)}"
        )
        reply = self._call(f'{script}; pwd -P; echo "$SSH_CONNECTION"').split("\n")
        if len(reply) != 3 or not reply[0].startswith("/"):
            # Skipping the text here is no way out: it would be in every result too.
            raise RunError(
                f"SSH host {host}: its shell prints text when a command starts "
                f"({reply[0]!r}); make its start-up file, e.g. ~/.bashrc, silent for "
                "non-interactive shells"
            )
        self._base = reply[0]
        self.core_address = address or self._origin(reply[1])
        self._run: str | None = None
        self._folders: dict[str, str] = {}

    def _origin(self, connection: str) -> str:
        """Return the address the SSH connection comes from: how the host sees us."""
        address = connection.partition(" ")[0]
        try:
            ipaddress.ip_address(address)
        except ValueError:
            raise RunError(
                f"SSH host {self.name} does not tell where the connection comes from "
                f"({connection!r}); set machines.address"
            ) from None
        return address

    def install(self, manifests: Sequence[Manifest], run_dir: Path) -> None:
        """Send simulators the host does not have yet, and the run's inputs."""
        for manifest in manifests:
            self._folders[manifest.type] = self._install_simulator(manifest)
        self._run = self._call(
            f"cd {_q(self._base)}/runs; run=$(mktemp -d {_q(run_dir.name)}.XXXXXX); "
            'cd "$run"; tar xzf -; pwd -P',
            _pack(
                (path, path.relative_to(run_dir).as_posix())
                for name in _INPUTS
                for path in sorted((run_dir / name).rglob("*"))
                if path.is_file()
            ),
        ).strip()

    def _install_simulator(self, manifest: Manifest) -> str:
        """Return the simulator's folder on the host, with a ready environment."""
        # Next to each other like in the repository, as each lock file expects.
        root = manifest.folder.parents[1]
        archive = _pack(
            (path, path.relative_to(root).as_posix())
            for folder in (root / "sdk", manifest.folder)
            for path in _code(folder)
        )
        # The name holds the content, so runs of different versions stay apart.
        digest = hashlib.sha256(archive).hexdigest()[:12]
        code = f"{self._base}/code/{manifest.folder.name}-{digest}"
        folder = f"{code}/{manifest.folder.relative_to(root).as_posix()}"
        # Unpacked elsewhere first: an interrupted copy must not look complete.
        self._call(
            f"if [ ! -d {_q(code)} ]; then new=$(mktemp -d {_q(code)}.XXXXXX); "
            f'tar xzf - -C "$new"; mv "$new" {_q(code)}; else cat >/dev/null; fi; '
            f"{_PATH}; command -v uv >/dev/null || "
            "{ echo 'uv is missing; see https://docs.astral.sh/uv/' >&2; exit 1; }; "
            f"cd {_q(folder)}; uv sync --quiet --frozen --no-dev",
            archive,
        )
        return folder

    def path(self, relative: str) -> str:
        """Return where the run's copy of a file is."""
        return f"{self._run}/{relative}"

    def start(
        self,
        manifest: Manifest,
        arguments: Sequence[str],
        stdout: BinaryIO,
        stderr: BinaryIO,
    ) -> Popen:
        """Start a simulator and wait until the connection stands.

        One after the other, because an SSH server refuses many at the same moment.
        """
        variables = " ".join(f"{k}={_q(v)}" for k, v in PROCESS_VARIABLES.items())
        command = shlex.join([".venv/bin/python", *arguments])
        script = (
            f"cd {_q(self._folders[manifest.type])} && echo 'Started over SSH.' >&2 && "
            f"exec env {variables} {command}"
        )
        before = _size(stderr)
        process = popen([*SSH, self.name, _shell(script)], stdout, stderr)
        deadline = time.monotonic() + _START_TIMEOUT_S
        while _size(stderr) == before and process.poll() is None:
            if time.monotonic() > deadline:
                process.kill()
                process.wait()
                raise RunError(f"{self.name} did not answer in {_START_TIMEOUT_S:g} s")
            time.sleep(0.02)
        return process

    def close(self) -> None:
        """Remove the run's copy."""
        if self._run:
            self._call(f"rm -rf {_q(self._run)}")
            self._run = None

    def _call(self, script: str, data: bytes = b"") -> str:
        """Run a script on the host; return what it printed."""
        result = subprocess.run(
            [*SSH, self.name, _shell(f"set -e; {script}")],
            input=data,
            capture_output=True,
        )
        if result.returncode:
            reason = result.stderr.decode(errors="replace").strip()
            raise RunError(f"SSH host {self.name}: {reason or 'the connection failed'}")
        return result.stdout.decode(errors="replace")


_q = shlex.quote


def _shell(script: str) -> str:
    """Return a command that runs in a plain shell, whatever the login shell is."""
    return f"exec sh -c {_q(script)}"


def _size(file: BinaryIO) -> int:
    return Path(file.name).stat().st_size


def _code(folder: Path) -> list[Path]:
    """Return a project's own files: no environment, caches or tests."""
    return sorted(
        path
        for path in folder.rglob("*")
        if path.is_file()
        and not any(
            part in _NOT_CODE or part.startswith(".")
            for part in path.relative_to(folder).parent.parts
        )
    )


def _pack(files: Iterable[tuple[Path, str]]) -> bytes:
    """Return a tar archive that is the same for the same contents."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path, name in files:
            info = tarfile.TarInfo(name)
            info.size = path.stat().st_size
            info.mode = 0o644
            with path.open("rb") as handle:
                archive.addfile(info, handle)
    # mtime=0: gzip would otherwise put the current time into the header.
    return gzip.compress(buffer.getvalue(), compresslevel=3, mtime=0)
