"""Nets: where each grid's net comes from, and what its loads look like."""

import json
import logging
import subprocess
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gridlock.environments import PythonFinder, child_environment
from gridlock.errors import ExperimentError, Problems
from gridlock.experiment import FILES, NET_SUFFIXES, Node, Source
from gridlock.manifests import Manifest

if TYPE_CHECKING:
    from gridlock.infdb import InfdbGrid, LoadInfo

_LOG_TAIL = 30

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class NetSource:
    """One net. Equal sources are prepared once, however many grids use them."""

    kind: str
    value: str
    infdb: "InfdbGrid | None" = None

    @property
    def request(self) -> dict[str, str]:
        """Return the source as `prepare` reads it."""
        return {self.kind: self.value}


@dataclass(frozen=True)
class Load:
    """A load a child can be placed on."""

    bus: int
    vn_kv: float
    name: str
    attributes: Mapping[str, Any]

    def as_infdb(self) -> "LoadInfo":
        """Return the load the way the InfDB client reads it."""
        from gridlock.infdb import LoadInfo

        return LoadInfo(self.bus, self.vn_kv, self.name, self.attributes)


@dataclass(frozen=True)
class Net:
    """A prepared net."""

    path: Path
    buses: int
    slacks_kv: tuple[float, ...]
    loads: Mapping[int, Load]


Nets = Mapping[tuple[str, NetSource], Net]
"""Prepared nets by simulator type and source."""


@cache
def files_by_load(folder: Path) -> dict[int, Path]:
    """Return the net of each load from a folder of `load_<idx>.json|.xlsx`."""
    if not folder.is_dir():
        raise ValueError(f"directory {folder} with one net per load does not exist")
    nets: dict[int, Path] = {}
    folders: set[int] = set()
    wrong = []
    for entry in sorted(folder.iterdir()):
        number = entry.stem.removeprefix("load_")
        valid = (
            entry.stem != number and number.isdecimal() and str(int(number)) == number
        )
        if valid and entry.is_dir() and not entry.suffix:
            folders.add(int(number))
        elif valid and entry.suffix in NET_SUFFIXES and int(number) not in nets:
            nets[int(number)] = entry
        else:
            wrong.append(entry.name)
    wrong += [f"load_{i}/ (no net of that name)" for i in sorted(folders - nets.keys())]
    if wrong:
        raise ValueError(
            f"{folder} may hold one load_<index>.json or .xlsx per load and folders "
            f"named like them, but also holds: {', '.join(wrong)}"
        )
    if not nets:
        raise ValueError(f"{folder} holds no load_<index>.json or .xlsx")
    return dict(sorted(nets.items()))


class SourceResolver:
    """Turns the source of a grid node into nets, asking InfDB once per node."""

    def __init__(self, cache_dir: Path) -> None:
        """Set where downloaded nets are kept."""
        self._cache_dir = cache_dir
        self._infdb: dict[tuple[Any, ...], list[NetSource]] = {}

    def by_load(self, node: Node, parent: NetSource) -> dict[int, NetSource]:
        """Return the nets of a node with placement 'files'."""
        folder = _source(node).value
        if folder is None:
            folder = Path(parent.value).with_suffix("")
        nets = files_by_load(folder)
        return {i: NetSource("file", str(path)) for i, path in nets.items()}

    def in_order(self, node: Node) -> list[NetSource]:
        """Return a node's nets; more than one only for InfDB."""
        source = _source(node)
        if source.kind != "infdb":
            return [NetSource(source.kind, str(source.value))]
        if source.value not in self._infdb:
            from gridlock.infdb import InfdbError, fetch_grids

            try:
                grids = fetch_grids(source.value, self._cache_dir)
            except InfdbError as error:
                raise ValueError(str(error)) from error
            self._infdb[source.value] = [
                NetSource("file", str(grid.path), grid) for grid in grids
            ]
        return self._infdb[source.value]

    def collect(self, root: Node) -> set[tuple[str, NetSource]]:
        """Return every net the experiment can need, before any is opened."""
        problems = Problems()
        found: set[tuple[str, NetSource]] = set()

        def visit(node: Node, parent: NetSource | None) -> None:
            try:
                if node.placement == FILES and parent:
                    nets: Iterable[NetSource] = self.by_load(node, parent).values()
                else:
                    nets = self.in_order(node)
            except ValueError as error:
                problems.add(node.path, error)
                return
            grids = [child for child in node.children if child.role == "grid"]
            for net in nets:
                found.add((node.manifest.type, net))
                for child in grids:
                    visit(child, net)

        visit(root, None)
        problems.raise_if_any()
        return found


def prepare_nets(
    needed: Iterable[tuple[str, NetSource]],
    manifests: Mapping[str, Manifest],
    python_for: PythonFinder,
    folder: Path,
) -> Nets:
    """Let each grid simulator convert its nets, one call per simulator type."""
    by_type: dict[str, list[NetSource]] = defaultdict(list)
    for type_, source in sorted(needed, key=lambda n: (n[0], n[1].kind, n[1].value)):
        by_type[type_].append(source)
    prepared: dict[tuple[str, NetSource], Net] = {}
    folder.mkdir(parents=True, exist_ok=True)
    for type_, sources in by_type.items():
        ids = {
            f"{type_}-{i}-{Path(source.value).stem}": source
            for i, source in enumerate(sources)
        }
        response = _call_prepare(manifests[type_], ids, python_for, folder)
        for id_, source in ids.items():
            raw = response[id_]
            prepared[type_, source] = Net(
                path=_net_path(folder, id_),
                buses=raw["buses"],
                slacks_kv=tuple(slack["vn_kv"] for slack in raw["slacks"]),
                loads={int(i): Load(**load) for i, load in raw["loads"].items()},
            )
    return prepared


def _net_path(folder: Path, id_: str) -> Path:
    return folder / f"{id_}.json"


def _call_prepare(
    manifest: Manifest,
    sources: Mapping[str, NetSource],
    python_for: PythonFinder,
    folder: Path,
) -> dict[str, Any]:
    assert manifest.prepare
    request = folder / f"{manifest.type}.request.json"
    response = folder / f"{manifest.type}.response.json"
    nets = {
        id_: {"source": source.request, "output": str(_net_path(folder, id_))}
        for id_, source in sources.items()
    }
    request.write_text(json.dumps({"nets": nets}, indent=1), encoding="utf-8")
    result = subprocess.run(
        [python_for(manifest), "-m", manifest.prepare, request, response],
        cwd=manifest.folder,
        env=child_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    if result.returncode:
        tail = "\n".join(result.stdout.splitlines()[-_LOG_TAIL:])
        raise ExperimentError(
            [f"simulator '{manifest.type}' could not prepare the nets:\n{tail}"]
        )
    _pass_on_warnings(manifest, sources, result.stdout)
    return json.loads(response.read_text(encoding="utf-8"))["nets"]


def _pass_on_warnings(
    manifest: Manifest, sources: Mapping[str, NetSource], output: str
) -> None:
    """Log the warnings of `prepare`, each with the net named before it."""
    about = f"simulator '{manifest.type}'"
    for line in output.splitlines():
        level, _, text = line.partition(" ")
        id_ = text.removeprefix("preparing ")
        if level == "INFO" and id_ in sources:
            about = sources[id_].value
        elif level == "WARNING":
            log.warning("%s: %s", about, text)


def _source(node: Node) -> Source:
    if node.source is None:
        raise TypeError(f"{node.path} is a grid without a source")
    return node.source
