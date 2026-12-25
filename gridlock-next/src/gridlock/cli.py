"""The `gridlock` command."""

import argparse
import logging
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from gridlock.environments import Environments, PythonFinder
from gridlock.errors import ExperimentError, RunError
from gridlock.experiment import Experiment, load_experiment
from gridlock.export import (
    DATABASE_URL,
    LiveExport,
    check_database,
    database_url,
    export_run,
)
from gridlock.machines.fleet import open_fleet
from gridlock.manifests import SOURCE_KEYS, Field, load_manifests
from gridlock.planning import Instance, ranges
from gridlock.prepare import Plan, prepare_run
from gridlock.results import RunRecord, create_run_dir, merge_results, summarize
from gridlock.runner import Progress, run_processes

ROOT = Path(__file__).resolve().parents[2]
SIMULATORS = ROOT / "simulators"
DATA = ROOT / "data"
RUNS = ROOT / "runs"
CACHE = ROOT / "cache" / "infdb"

log = logging.getLogger(__name__)

BAD_EXPERIMENT, FAILED_RUN, INTERRUPTED = 2, 1, 130


def main(arguments: Sequence[str] | None = None) -> int:
    """Run a command and return its exit code."""
    args = _parser().parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    # `kill` should clean up like Ctrl-C does.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        args.command(args)
    except ExperimentError as error:
        count = len(error.problems)
        print(f"{count} problem{'s' * (count > 1)} found:", file=sys.stderr)
        for problem in error.problems:
            print(f"  - {problem}", file=sys.stderr)
        return BAD_EXPERIMENT
    except RunError as error:
        print(f"Error: {error}", file=sys.stderr)
        return FAILED_RUN
    except KeyboardInterrupt:
        print("Interrupted; all processes are stopped.", file=sys.stderr)
        return INTERRUPTED
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gridlock", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    run = commands.add_parser("run", help="simulate an experiment")
    run.add_argument("experiment", type=Path)
    run.add_argument("--timeout", type=float, metavar="S", help="give up after S s")
    run.add_argument("--runs-dir", type=Path, default=RUNS, help="default: %(default)s")
    run.set_defaults(command=_run)

    check = commands.add_parser("check", help="find every problem without running")
    check.add_argument("experiment", type=Path)
    check.set_defaults(command=_check)

    plan = commands.add_parser("plan", help="show what an experiment expands to")
    plan.add_argument("experiment", type=Path)
    plan.set_defaults(command=_plan)

    simulators = commands.add_parser("simulators", help="list types and their config")
    simulators.set_defaults(command=_simulators)

    sync = commands.add_parser("sync", help="create simulator environments now")
    sync.add_argument("types", nargs="*", metavar="TYPE", help="default: all")
    sync.set_defaults(command=_sync)

    infdb = commands.add_parser("infdb", help="list the InfDB grids of a postcode")
    infdb.add_argument("plz", type=int, metavar="PLZ")
    infdb.set_defaults(command=_infdb)

    summary = commands.add_parser("summary", help="show the key figures of a run")
    summary.add_argument("run_dir", type=Path)
    summary.set_defaults(command=_summary)

    export = commands.add_parser(
        "export", help=f"write finished runs into the database {DATABASE_URL}"
    )
    export.add_argument("run_dirs", type=Path, nargs="+", metavar="RUN_DIR")
    export.set_defaults(command=_export)
    return parser


def _say(text: object, end: str = "\n") -> None:
    """Print, or go on silently once nobody reads any more, as after `| head`."""
    try:
        print(text, end=end, flush=True)
    except OSError as error:
        # Also takes what is still buffered, which Python writes when it ends.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, sys.stdout.fileno())
        os.close(nowhere)
        if not isinstance(error, BrokenPipeError):
            raise RunError(f"cannot print: {error}") from error


def _tell(text: object, end: str = "\n") -> None:
    """Print about a run, which must not depend on where its output goes."""
    try:
        _say(text, end)
    except RunError as error:
        log.warning("The run goes on, but %s", error)


def _load(path: Path) -> Experiment:
    return load_experiment(path, load_manifests(SIMULATORS), DATA)


def _run(args: argparse.Namespace) -> None:
    experiment = _load(args.experiment)
    url = database_url()
    if url:
        check_database(url)
    python_for = Environments()
    run_dir = create_run_dir(args.runs_dir, experiment.name)
    _tell(f"Preparing {run_dir}")
    try:
        shutil.copyfile(experiment.path, run_dir / "experiment.yaml")
        plan = prepare_run(experiment, python_for, run_dir, CACHE)
    except BaseException:
        # Nothing ran, so there is nothing to keep.
        shutil.rmtree(run_dir)
        raise
    count = sum(len(process.instances) for process in plan.processes)
    _tell(f"Running {count} instances in {len(plan.processes)} processes")
    record = RunRecord(run_dir, plan)
    live = LiveExport(run_dir, url) if url else None
    try:
        with open_fleet(
            experiment.machines, plan.processes, python_for, run_dir
        ) as fleet:
            if fleet.several:
                record.place({name: m.name for name, m in fleet.places.items()})
            run_processes(
                *(plan.processes, fleet, run_dir), args.timeout, _progress_printer()
            )
        merge_results(run_dir, experiment.clock)
    except BaseException as error:
        if isinstance(error, KeyboardInterrupt):
            record.finish("aborted")
        else:
            record.finish("failed", str(error))
        if live:
            _finish_beside_an_error(live)
        raise
    record.finish("completed")
    try:
        if live:
            live.finish()
    finally:
        _tell("\n".join(summarize(run_dir)))
        _tell(f"Results are in {run_dir}")
    if live:
        _tell(f"The results database has them as {run_dir.name}")


def _finish_beside_an_error(live: LiveExport) -> None:
    """Send what a broken run left; a second error must not hide the first."""
    try:
        live.finish()
    except RunError as error:
        log.warning("%s", error)


def _progress_printer() -> Progress:
    """Count steps on one line of a terminal, or print every tenth of a run."""
    tenth = 0

    def show(done: int, total: int) -> None:
        nonlocal tenth
        if sys.stdout and sys.stdout.isatty():
            _tell(f"\rstep {done}/{total}", end="\n" * (done == total))
        elif done * 10 // total > tenth:
            tenth = done * 10 // total
            _tell(f"step {done}/{total}")

    return show


def _prepare_only(path: Path, python_for: PythonFinder) -> Plan:
    experiment = _load(path)
    with tempfile.TemporaryDirectory(prefix="gridlock-") as folder:
        return prepare_run(experiment, python_for, Path(folder), CACHE)


def _check(args: argparse.Namespace) -> None:
    python_for = Environments()
    plan = _prepare_only(args.experiment, python_for)
    # Afterwards the run needs no internet, which the nodes of a cluster often lack.
    # SSH hosts have environments of their own, which the first run creates there.
    if plan.experiment.machines.uses_here():
        for manifest in plan.experiment.manifests().values():
            python_for(manifest)
    count = sum(len(process.instances) for process in plan.processes)
    _say(f"{args.experiment} is valid: {count} instances")


def _plan(args: argparse.Namespace) -> None:
    plan = _prepare_only(args.experiment, Environments())
    clock = plan.experiment.clock
    _say(
        f"{plan.experiment.name}: {clock.start.isoformat()} to "
        f"{clock.time(clock.steps).isoformat()}, {clock.steps} steps of "
        f"{clock.step_s:g} s"
    )
    for root in plan.roots:
        _print_tree(root, 0)
    _say("Processes:")
    for process in plan.processes:
        _say(f"  {process.name}: {len(process.instances)} instance(s)")


def _print_tree(instance: Instance, depth: int) -> None:
    label = instance.name.rpartition("/")[2]
    line = f"{'  ' * depth}{label} ({instance.node.manifest.type})"
    if instance.load is not None and instance.node.placement is not None:
        line += f" on load {instance.load}"
    if instance.source and instance.net:
        line += f", {instance.source.value}, {instance.net.buses} buses"
        if unclaimed := instance.unclaimed_loads():
            line += f", loads without a child (0 W): {ranges(unclaimed)}"
    _say(line)
    for child in instance.children:
        _print_tree(child, depth + 1)


def _simulators(_: argparse.Namespace) -> None:
    for type_, manifest in load_manifests(SIMULATORS).items():
        traits = [manifest.role]
        if manifest.accepts_children:
            traits.append("site")
        if manifest.controllable:
            traits.append("controllable")
        _say(f"{type_} ({', '.join(traits)}, {manifest.engine})")
        _say(f"  {manifest.summary}")
        if manifest.role == "grid":
            _say(f"    one of {', '.join(SOURCE_KEYS)}: where the net comes from")
        for key, spec in manifest.config.items():
            _say(f"    {key}: {_describe(spec)}")
        for group in manifest.one_of:
            _say(f"    exactly one of: {', '.join(group)}")
        for key, others in manifest.requires.items():
            _say(f"    {key} also needs: {', '.join(others)}")
        for key, by_choice in manifest.when.items():
            for choice, rules in by_choice.items():
                for other in rules.requires:
                    _say(f"    {key} {choice} also needs: {other}")
                for group in rules.one_of:
                    _say(f"    {key} {choice} needs exactly one of: {', '.join(group)}")
        for keys in manifest.order:
            _say(f"    {' <= '.join(keys)}")


def _describe(spec: Field) -> str:
    parts = [spec.kind]
    if spec.kind == "quantity":
        parts[0] += f" in {spec.unit}"
    if spec.choices:
        parts[0] += f" {'|'.join(spec.choices)}"
    if spec.columns:
        columns = (
            f"{name} [{column.unit}]{'' if column.required else '?'}"
            for name, column in spec.columns.items()
        )
        parts[0] += f" with {', '.join(columns)}"
    if spec.required:
        parts.append("required")
    if spec.default is not None:
        parts.append(f"default {spec.default}")
    if spec.min is not None:
        parts.append(f"min {spec.min:g}")
    if spec.max is not None:
        parts.append(f"max {spec.max:g}")
    if spec.infdb:
        parts.append("or infdb")
    text = " ".join(spec.help.split())
    return ", ".join(parts) + (f" - {text}" if text else "")


def _sync(args: argparse.Namespace) -> None:
    manifests = load_manifests(SIMULATORS)
    unknown = sorted(set(args.types) - manifests.keys())
    if unknown:
        raise ExperimentError(
            [f"unknown simulator type '{type_}'" for type_ in unknown]
        )
    python_for = Environments()
    for type_ in args.types or manifests:
        _say(f"{type_}: {python_for(manifests[type_])}")


def _infdb(args: argparse.Namespace) -> None:
    from gridlock.infdb import InfdbError, list_grids

    try:
        grids = list_grids(args.plz)
    except InfdbError as error:
        raise RunError(str(error)) from error
    if not grids:
        raise RunError(f"InfDB has no grids for postcode {args.plz}")
    _say("version     created     kcid  bcid  transformer  buildings")
    for grid in grids:
        kva = "?" if grid.transformer_kva is None else grid.transformer_kva
        _say(
            f"{grid.version:<10}  {grid.created:%Y-%m-%d}  {grid.kcid:>4}  "
            f"{grid.bcid:>4}  {kva:>7} kVA  {grid.buildings:>9}"
        )


def _summary(args: argparse.Namespace) -> None:
    _say("\n".join(summarize(args.run_dir)))


def _export(args: argparse.Namespace) -> None:
    url = database_url()
    if not url:
        raise RunError(f"set {DATABASE_URL} in the environment or in {ROOT / '.env'}")
    for run_dir in args.run_dirs:
        _say(f"{run_dir.resolve().name}: {export_run(run_dir, url)} rows")
