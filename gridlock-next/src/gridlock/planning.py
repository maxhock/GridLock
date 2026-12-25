"""From nodes to instances: which load each stands on, with which net and data."""

from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

from gridlock.errors import Problems
from gridlock.experiment import FILES, FILL, Experiment, Node
from gridlock.manifests import INFDB_UNITS, Field
from gridlock.nets import Net, Nets, NetSource, SourceResolver
from gridlock.series import InfdbSeries, SeriesSource, align_series, write_series
from gridlock.units import conversion_factor

_VOLTAGE_TOLERANCE = 1e-6
_RUN_CLOCK_AHEAD_OF_UTC = timedelta(hours=1)
"""InfDB covers Germany and stores UTC; the run's clock is German standard time."""


@dataclass
class Instance:
    """A node after placement: one model in one process."""

    name: str
    node: Node
    grid: "Instance | None"
    """The grid this instance is connected to; None for a root grid."""
    load: int | None
    """The load of `grid` it drives; children of a site share the site's load."""
    config: dict[str, Any]
    net: Net | None = None
    source: NetSource | None = None
    series: dict[str, Path] = field(default_factory=dict)
    children: list["Instance"] = field(default_factory=list)

    @property
    def level(self) -> int:
        """Return the number of grids above this instance."""
        return 0 if self.grid is None else self.grid.level + 1

    @property
    def driven_load(self) -> int:
        """Return `load` for an instance that is known to have one."""
        if self.load is None:
            raise TypeError(f"{self.name} is a root grid and drives no load")
        return self.load

    @property
    def role(self) -> str:
        """Return the role of the simulator."""
        return self.node.role

    def walk(self) -> Iterator["Instance"]:
        """Yield this instance and everything below it."""
        yield self
        for child in self.children:
            yield from child.walk()

    def unclaimed_loads(self) -> list[int]:
        """Return the loads of a grid that nothing drives; they stay at 0 W."""
        assert self.net
        return sorted(self.net.loads.keys() - {child.load for child in self.children})


class Expander:
    """Resolves placement and clones subtrees, collecting every problem."""

    def __init__(self, nets: Nets, resolver: SourceResolver) -> None:
        """Use nets that were prepared beforehand."""
        self._nets = nets
        self._resolver = resolver
        self._problems = Problems()

    def expand(self, root: Node) -> list[Instance]:
        """Return the root grids with all instances below them."""
        sources = self._resolver.in_order(root)
        roots = [
            self._grid(root, self._root_name(root, source), source)
            for source in sources
        ]
        for name in {
            r.name for r in roots if [o.name for o in roots].count(r.name) > 1
        }:
            self._problems.add(root.path, f"the InfDB queries select {name} twice")
        self._problems.raise_if_any()
        return roots

    @staticmethod
    def _root_name(root: Node, source: NetSource) -> str:
        return f"{root.id}_{source.infdb.name}" if source.infdb else root.id

    def _grid(
        self,
        node: Node,
        name: str,
        source: NetSource,
        parent: Instance | None = None,
        load: int | None = None,
    ) -> Instance:
        net = self._nets[node.manifest.type, source]
        instance = Instance(
            name, node, parent, load, node.config | {"net": str(net.path)}, net, source
        )
        if parent:
            self._check_coupling(instance, parent)
        elif not net.slacks_kv:
            self._problems.add(node.path, f"{source.value} has no slack (ext_grid)")
        for child, placed in self._place(node, net, source):
            for index, child_source in placed.items():
                child_name = f"{name}/{child.id}_{index}"
                if child_source:
                    made = self._grid(child, child_name, child_source, instance, index)
                else:
                    made = _device(child, child_name, instance, index)
                instance.children.append(made)
        return instance

    def _check_coupling(self, instance: Instance, parent: Instance) -> None:
        net, source, load = instance.net, instance.source, instance.driven_load
        assert net and source and parent.net
        if len(net.slacks_kv) != 1:
            self._problems.add(
                instance.node.path,
                f"{source.value} must have exactly one slack (ext_grid) to hang on "
                f"load {load}, it has {len(net.slacks_kv)}",
            )
            return
        expected, own = parent.net.loads[load].vn_kv, net.slacks_kv[0]
        if abs(own - expected) > _VOLTAGE_TOLERANCE * expected:
            self._problems.add(
                instance.node.path,
                f"the slack of {source.value} is at {own:g} kV, but load {load} of "
                f"{parent.node.path} is at {expected:g} kV",
            )

    def _place(
        self, grid: Node, net: Net, source: NetSource
    ) -> list[tuple[Node, dict[int, NetSource | None]]]:
        """Return, for each child, its loads and for a grid the net on each."""
        placed: dict[str, dict[int, NetSource | None]] = {}
        claimed: dict[int, str] = {}
        for child in grid.children:
            if child.placement == FILL:
                continue
            by_file: Mapping[int, NetSource | None] = (
                self._resolver.by_load(child, source)
                if child.placement == FILES
                else dict.fromkeys(child.placement or ())  # type: ignore[arg-type]
            )
            unknown = sorted(by_file.keys() - net.loads.keys())
            if unknown:
                self._problems.add(
                    child.path, f"{source.value} has no load {ranges(unknown)}"
                )
            valid = {i: s for i, s in by_file.items() if i in net.loads}
            for index in valid.keys() & claimed.keys():
                self._problems.add(
                    child.path, f"load {index} is already taken by '{claimed[index]}'"
                )
            claimed |= dict.fromkeys(valid, child.id)
            placed[child.id] = valid
        for child in grid.children:
            if child.placement == FILL:
                free = sorted(net.loads.keys() - claimed.keys())
                if not free:
                    self._problems.add(
                        child.path, f"no load of {source.value} is left to fill"
                    )
                placed[child.id] = dict.fromkeys(free)
        for child in grid.children:
            if child.role == "grid" and child.placement != FILES:
                placed[child.id] = self._assign_sources(child, list(placed[child.id]))
        return [(child, placed[child.id]) for child in grid.children]

    def _assign_sources(
        self, child: Node, loads: list[int]
    ) -> dict[int, NetSource | None]:
        """Give one net to every load, or InfDB's nets one after the other."""
        sources = self._resolver.in_order(child)
        if child.source and child.source.kind != "infdb":
            return dict.fromkeys(loads, sources[0])
        if len(sources) != len(loads):
            self._problems.add(
                child.path,
                f"config.infdb: selects {len(sources)} grids for {len(loads)} loads; "
                "it must be one grid per load",
            )
        return dict(zip(loads, sources, strict=False))


def _device(node: Node, name: str, grid: Instance, load: int) -> Instance:
    instance = Instance(name, node, grid, load, dict(node.config))
    instance.children = [
        _device(child, f"{name}/{child.id}", grid, load) for child in node.children
    ]
    return instance


def write_data(
    roots: list[Instance], experiment: Experiment, folder: Path, cache_dir: Path
) -> None:
    """Give every instance its series files and the values InfDB has for its load."""
    problems = Problems()
    shared: dict[tuple[str, str], Path] = {}
    by_grid: dict[int, list[Instance]] = defaultdict(list)
    for instance in (i for root in roots for i in root.walk()):
        node = instance.node
        for key, source in node.series.items():
            if isinstance(source, InfdbSeries):
                continue
            # Clones of a node read the same file.
            if (node.path, key) not in shared:
                spec = node.manifest.config[key]
                table = align_series(
                    source, spec, experiment.clock, node.forecast_steps
                )
                shared[node.path, key] = write_series(table, folder)
            instance.series[key] = shared[node.path, key]
        if instance.grid:
            by_grid[id(instance.grid)].append(instance)
    for members in by_grid.values():
        grid = members[0].grid
        if grid and grid.source and grid.source.infdb:
            _fetch_energy(grid, members, cache_dir, problems)
            _fetch_series(grid, members, experiment, folder, cache_dir, problems)
    problems.raise_if_any()


def _fetch_energy(
    grid: Instance, members: list[Instance], cache_dir: Path, problems: Problems
) -> None:
    wanted: dict[float | None, list[tuple[Instance, str, Field]]] = defaultdict(list)
    for member in members:
        for key, value in member.node.infdb_values.items():
            wanted[value.household_wh].append((member, key, value.spec))
    if not wanted:
        return
    from gridlock.infdb import InfdbError, annual_electricity

    assert grid.net and grid.source and grid.source.infdb
    for household_wh, users in wanted.items():
        loads = {
            m.driven_load: grid.net.loads[m.driven_load].as_infdb() for m, *_ in users
        }
        try:
            energy = annual_electricity(
                grid.source.infdb, loads, cache_dir, household_wh
            )
        except InfdbError as error:
            problems.add(grid.name, error)
            continue
        for member, key, spec in users:
            assert spec.infdb
            factor = conversion_factor(INFDB_UNITS[spec.infdb], spec.unit)
            try:
                member.config[key] = spec.check_limits(
                    energy[member.driven_load] * factor
                )
            except ValueError as error:
                problems.add(member.name, f"config.{key} from InfDB: {error}")


def _fetch_series(
    grid: Instance,
    members: list[Instance],
    experiment: Experiment,
    folder: Path,
    cache_dir: Path,
    problems: Problems,
) -> None:
    wanted: dict[tuple[str, int], list[tuple[Instance, str]]] = defaultdict(list)
    for member in members:
        for key, source in member.node.series.items():
            if isinstance(source, InfdbSeries):
                wanted[source.name, member.node.forecast_steps].append((member, key))
    if not wanted:
        return
    from gridlock.infdb import InfdbError, Window, fetch_demand

    assert grid.net and grid.source and grid.source.infdb
    clock = replace(
        experiment.clock, start=experiment.clock.start - _RUN_CLOCK_AHEAD_OF_UTC
    )
    for (name, forecast_steps), users in wanted.items():
        loads = {
            m.driven_load: grid.net.loads[m.driven_load].as_infdb() for m, _ in users
        }
        window = Window(clock.start, clock.time(clock.steps + forecast_steps))
        try:
            demand = fetch_demand(grid.source.infdb, loads, name, window, cache_dir)
        except InfdbError as error:
            problems.add(grid.name, error)
            continue
        for member, key in users:
            wish = member.node.series[key]
            assert isinstance(wish, InfdbSeries)
            series = demand[member.driven_load]
            try:
                source = SeriesSource(
                    series.path,
                    {wish.column: "value"},
                    factor=conversion_factor(series.unit, wish.unit),
                )
                spec = member.node.manifest.config[key]
                table = align_series(source, spec, clock, forecast_steps)
            except ValueError as error:
                problems.add(member.name, f"config.{key}: {error}")
                continue
            member.series[key] = write_series(table, folder)


def ranges(numbers: list[int], limit: int = 20) -> str:
    """Write sorted numbers compactly: 1-4, 7."""
    parts: list[list[int]] = []
    for number in numbers:
        if parts and parts[-1][1] == number - 1:
            parts[-1][1] = number
        else:
            parts.append([number, number])
    texts = [str(a) if a == b else f"{a}-{b}" for a, b in parts]
    return ", ".join(texts[:limit]) + ", ..." * (len(texts) > limit)
