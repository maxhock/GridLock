"""The nodes of the SLURM job the core runs in."""

import os
import re
import shutil
import subprocess

from gridlock.environments import PythonFinder, child_environment
from gridlock.errors import RunError
from gridlock.machines.machine import Local

# Requests of the job that `srun` would apply to every single process again. Some of
# them contradict our own options, which is an error.
_JOB_REQUESTS = re.compile(
    r"SLURM_(MEM_PER_\w+|CPUS_PER_\w+|NTASKS\w*|NPROCS|TRES_PER_TASK|DISTRIBUTION"
    r"|TASKS_PER_NODE|NNODES|JOB_NUM_NODES|GPUS\w*|GRES\w*|EXACT|EXCLUSIVE|CPU_BIND\w*)"
)


class SlurmNode(Local):
    """A node of the job; environments and run directory are on a shared disk."""

    def _prefix(self) -> list[str]:
        # Every process may use the whole node, like on a computer without SLURM:
        # the kernel balances them better than fixed shares would.
        options = ["--overlap", "--mem=0", "--cpu-bind=none", "--nodes=1", "--ntasks=1"]
        return ["srun", *options, f"--nodelist={self.name}"]

    def _environment(self) -> dict[str, str]:
        environment = child_environment()
        return {k: v for k, v in environment.items() if not _JOB_REQUESTS.fullmatch(k)}


def job_nodes(python_for: PythonFinder) -> tuple[list[SlurmNode], str]:
    """Return the nodes of our job, and the network address of the last one."""
    if "SLURM_JOB_ID" not in os.environ or shutil.which("srun") is None:
        raise RunError(
            "machines: slurm needs a SLURM job; start `gridlock run` with sbatch or "
            "salloc (see docs/machines.md)"
        )
    names = _scontrol("show", "hostnames", os.environ["SLURM_JOB_NODELIST"]).split()
    found = re.search(r"\bNodeAddr=(\S+)", _scontrol("show", "node", names[-1]))
    return [SlurmNode(python_for, name) for name in names], (
        found[1] if found else names[-1]
    )


def _scontrol(*arguments: str) -> str:
    result = subprocess.run(["scontrol", *arguments], capture_output=True, text=True)
    if result.returncode:
        raise RunError(f"scontrol {' '.join(arguments)} failed: {result.stderr}")
    return result.stdout
