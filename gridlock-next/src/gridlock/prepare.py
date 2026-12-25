"""Everything that happens before the first process starts."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gridlock.environments import PythonFinder
from gridlock.experiment import Experiment
from gridlock.nets import SourceResolver, prepare_nets
from gridlock.planning import Expander, Instance, write_data
from gridlock.wiring import Process, Wiring, group, write_specs


@dataclass(frozen=True)
class Plan:
    """A run that is ready to start."""

    experiment: Experiment
    roots: list[Instance]
    processes: list[Process]
    specs: Mapping[str, Path]


def prepare_run(
    experiment: Experiment, python_for: PythonFinder, run_dir: Path, cache_dir: Path
) -> Plan:
    """Fetch and convert nets, resolve placement, write series and specs."""
    resolver = SourceResolver(cache_dir)
    nets = prepare_nets(
        resolver.collect(experiment.root),
        experiment.manifests(),
        python_for,
        run_dir / "nets",
    )
    roots = Expander(nets, resolver).expand(experiment.root)
    write_data(roots, experiment, run_dir / "series", cache_dir)
    processes = group(roots, experiment.processes)
    wiring = Wiring(roots, experiment.convergence)
    specs = write_specs(
        processes, wiring, experiment.clock, experiment.convergence.max_rounds, run_dir
    )
    return Plan(experiment, roots, processes, specs)
