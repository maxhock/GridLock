"""Time series: from any CSV to exactly one value per step."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from gridlock.clock import Clock
from gridlock.manifests import Field, existing_file

TIME = "time"
_TOLERANCE_S = 1e-6


@dataclass(frozen=True)
class SeriesSource:
    """The CSV behind a series field: `columns` maps the field's names to the CSV's."""

    file: Path
    columns: Mapping[str, str]
    align_start: bool = False
    factor: float = 1.0


@dataclass(frozen=True)
class InfdbSeries:
    """A series field filled with the InfDB time series of the load it sits on."""

    name: str
    column: str
    unit: str


@dataclass(frozen=True)
class Samples:
    """Values that hold from their time to the next, and the last until `end`."""

    times: np.ndarray
    end: float
    values: Mapping[str, np.ndarray] = field(default_factory=dict)

    def per_step(self, name: str, step_s: float, steps: int) -> np.ndarray:
        """Return the time-weighted mean of a column over each step."""
        edges = np.arange(steps + 1) * step_s
        inside = (self.times > edges[0]) & (self.times < edges[-1])
        starts = np.union1d(edges[:-1], self.times[inside])
        # Weights are shares of a step, so a value that holds for a whole step has
        # the weight 1 and comes out unchanged.
        weights = np.diff(np.append(starts, edges[-1])) / step_s
        held = np.searchsorted(self.times, starts, side="right") - 1
        weighted = self.values[name][np.maximum(held, 0)] * weights
        return np.add.reduceat(weighted, np.searchsorted(starts, edges[:-1]))


def parse_series(value: object, spec: Field, data: Path) -> SeriesSource | InfdbSeries:
    """Read what an experiment says about a series field."""
    raw = {"file": value} if isinstance(value, str) else value
    if not isinstance(raw, dict):
        raise ValueError("must be a file name or a mapping with 'file' or 'infdb'")
    if "infdb" in raw:
        required = [n for n, column in spec.columns.items() if column.required]
        if len(required) != 1:
            raise ValueError("cannot come from InfDB: it needs more than one column")
        if raw.keys() != {"infdb"} or not isinstance(raw["infdb"], str):
            raise ValueError("'infdb' takes the name of a time series and nothing else")
        return InfdbSeries(raw["infdb"], required[0], spec.columns[required[0]].unit)
    unknown = raw.keys() - {"file", "columns", "align"}
    if unknown or "file" not in raw:
        raise ValueError(f"takes file, columns and align, not {sorted(map(str, raw))}")
    align = raw.get("align", "calendar")
    if align not in ("calendar", "start"):
        raise ValueError(f"align must be calendar or start, not '{align}'")
    file = existing_file(raw["file"], data)
    return SeriesSource(
        file, _map_columns(raw.get("columns", {}), spec, file), align == "start"
    )


def _map_columns(given: object, spec: Field, file: Path) -> dict[str, str]:
    """Return the CSV column of each field column that the CSV provides."""
    if not isinstance(given, dict):
        raise ValueError("columns must map a name of this field to a CSV column")
    unknown = given.keys() - spec.columns.keys()
    if unknown:
        names = sorted(map(str, unknown))
        raise ValueError(f"has no column {names}; it has {[*spec.columns]}")
    present = list(_read_csv(file).columns)
    mapping = {}
    for name, column in spec.columns.items():
        source = given.get(name, name)
        if source in present and source != TIME:
            mapping[name] = source
        elif column.required or name in given:
            raise ValueError(f"{file} has no column '{source}'; it has {present}")
    if not mapping:
        raise ValueError(f"{file} has none of {[*spec.columns]}; it has {present}")
    return mapping


@lru_cache(maxsize=32)
def _read_csv(path: Path) -> pd.DataFrame:
    try:
        table = pd.read_csv(path)
    except (OSError, ValueError) as error:
        raise ValueError(f"{path} is not a readable CSV: {error}") from error
    if TIME not in table.columns:
        raise ValueError(f"{path} has no '{TIME}' column")
    if len(table) < 2:
        raise ValueError(f"{path} needs at least two rows to define an interval")
    return table


def _seconds(path: Path, start: Clock) -> np.ndarray:
    """Return the CSV's times as seconds after the start of the run."""
    column = _read_csv(path)[TIME]
    if pd.api.types.is_numeric_dtype(column):
        seconds = column.to_numpy(dtype=float)
    else:
        try:
            stamps = pd.to_datetime(column, format="ISO8601")
        except ValueError as error:
            raise ValueError(f"{path}: '{TIME}' is not ISO 8601: {error}") from error
        if getattr(stamps.dt, "tz", None) is not None:
            raise ValueError(
                f"{path}: times must not have a UTC offset, like the times of the run"
            )
        seconds = (stamps - pd.Timestamp(start.start)).dt.total_seconds().to_numpy()
    if not np.isfinite(seconds).all():
        raise ValueError(f"{path}: '{TIME}' has empty cells")
    wrong = np.flatnonzero(np.diff(seconds) <= 0)
    if wrong.size:
        raise ValueError(f"{path}: times do not increase in data row {wrong[0] + 2}")
    return seconds


def read_samples(source: SeriesSource, clock: Clock) -> Samples:
    """Read the used columns of a CSV on the run's time axis."""
    times = _seconds(source.file, clock)
    if source.align_start:
        times = times - times[0]
    values = {}
    for name, column in source.columns.items():
        cells = pd.to_numeric(_read_csv(source.file)[column], errors="coerce")
        numbers = cells.to_numpy(dtype=float)
        bad = np.flatnonzero(~np.isfinite(numbers))
        if bad.size:
            raise ValueError(
                f"{source.file}: column '{column}' has no number in data row "
                f"{bad[0] + 1}"
            )
        values[name] = numbers * source.factor
    return Samples(times, times[-1] + (times[-1] - times[-2]), values)


def align_series(
    source: SeriesSource, spec: Field, clock: Clock, forecast_steps: int
) -> pd.DataFrame:
    """Return the field's table: `Clock.rows` rows, one per step."""
    samples = read_samples(source, clock)
    steps = clock.rows(forecast_steps)
    needed = steps * clock.step_s
    if samples.times[0] > _TOLERANCE_S or samples.end < needed - _TOLERANCE_S:
        have = [clock.time(s / clock.step_s) for s in (samples.times[0], samples.end)]
        ahead = steps - clock.steps
        forecast = f", {ahead} step(s) past its end for the forecast" * bool(ahead)
        raise ValueError(
            f"{source.file} covers {have[0].isoformat()} to {have[1].isoformat()}, "
            f"but the run needs {clock.start.isoformat()} to "
            f"{clock.time(steps).isoformat()}{forecast}"
        )
    table = {}
    for name, column in spec.columns.items():
        if name in source.columns:
            table[name] = samples.per_step(name, clock.step_s, steps)
        elif column.default is not None:
            table[name] = np.full(steps, column.default)
    return pd.DataFrame(table)


def write_series(table: pd.DataFrame, folder: Path) -> Path:
    """Write a table under a name made from its content, so equal ones are shared."""
    text = table.to_csv(index=False, lineterminator="\n")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{hashlib.sha256(text.encode()).hexdigest()[:16]}.csv"
    path.write_text(text, encoding="utf-8")
    return path
