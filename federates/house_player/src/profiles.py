"""Load profiles in every form an experiment may give a load player's ``electrical_load``.

An experiment names one source per ``load`` node, in one of three shapes:

- **one profile**, played on every load the node is placed on: a ``.csv`` or
  ``.feather`` table with ``timestamp``, ``active_load`` (W) and optionally
  ``reactive_load`` (VAr);
- **a file per load**: a folder or a ``.zip`` holding ``load_<idx>.csv`` or
  ``load_<idx>.feather``, each shaped like the single profile;
- **a column per load**: an ``.xlsx`` workbook with the sheets ``active_load``
  (W) and optionally ``reactive_load`` (VAr), or an ``.h5`` file with those two
  keys, each a table of ``timestamp`` and one ``load_<idx>`` column per load; or
  an ``.npz`` archive of the arrays ``timestamp`` (T), ``load_index`` (N),
  ``active_load`` (T x N) and optionally ``reactive_load`` (T x N).

The last two are bundles: composegen gives each load player ``<path>#load_<idx>``,
the profile of the load it drives. A missing reactive part is zero VAr, as it has
always been for the single CSV. Every shape names the two quantities the same way.

composegen reads this same module, through a Compose build context, to check every
profile before anything starts. So it is imported by path too (tools/parity_common)
and must not import from ``src``.
"""

import re
import threading
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import IO, cast

import numpy as np
import pandas as pd

SELECTOR = "#"
SINGLE_SUFFIXES = {".csv", ".feather"}
FILE_BUNDLE_SUFFIXES = {".zip"}
WIDE_SUFFIXES = {".xlsx", ".h5", ".npz"}
ACTIVE, REACTIVE = "active_load", "reactive_load"
# A single profile's names before every shape shared the two above. Refused rather
# than read: a file with ``active_load`` but the old ``reactive_power`` would
# otherwise play back as zero VAr without a word.
_RENAMED = {"base_load": ACTIVE, "reactive_power": REACTIVE}

_PROFILE_NAME = re.compile(r"load_(\d+)")
_MEMBER_NAME = re.compile(r"(load_\d+)(\.csv|\.feather)")
# Epoch stamps above this are shifted so the profile starts at t=0, the way the
# run's HELICS time does whatever wall clock it was configured with.
_EPOCH_THRESHOLD_S = 1_000_000
_lock = threading.RLock()


def profile_name(load_idx: int) -> str:
    """The name a load's profile has in a bundle: ``load_<idx>``."""
    return f"load_{load_idx}"


def is_bundle(path: Path) -> bool:
    """Whether ``path`` holds one profile per load rather than one for all."""
    suffix = path.suffix.lower()
    return path.is_dir() or suffix in FILE_BUNDLE_SUFFIXES | WIDE_SUFFIXES


def source_shape_error(name: str) -> str | None:
    """Why ``name`` cannot be a profile source, judged by its name alone.

    A name without a suffix is taken for a folder; whether it exists is checked
    where the files are read.
    """
    suffix = Path(name).suffix.lower()
    if not suffix or suffix in SINGLE_SUFFIXES | FILE_BUNDLE_SUFFIXES | WIDE_SUFFIXES:
        return None
    known = sorted(SINGLE_SUFFIXES | FILE_BUNDLE_SUFFIXES | WIDE_SUFFIXES)
    return f"unsupported suffix '{suffix}' (use a folder or one of {', '.join(known)})"


def read_profile(source: str) -> pd.DataFrame:
    """One load's profile: ``timestamp`` (s from the start), ``active_load``, ``reactive_load``.

    ``source`` is a single-profile file, or ``<bundle>#load_<idx>``. Every source is
    parsed once per process and its frames are shared, so a thousand players on
    one workbook parse it once and hold one copy. Callers must not modify them.
    """
    path, _, name = source.partition(SELECTOR)
    if not name:
        return _single(path)

    profiles = read_bundle(path)
    if name not in profiles:
        raise ValueError(
            f"{path} has no profile '{name}'; it holds {_summary(profiles)}."
        )
    return profiles[name]


def read_bundle(path: str | Path) -> dict[str, pd.DataFrame]:
    """Every profile in a bundle, by ``load_<idx>`` name, checked and normalised."""
    with _lock:
        return _bundle(str(path), _version(path))


def covered_seconds(profile: pd.DataFrame) -> float:
    """How far into the run a profile reaches: its last timestamp."""
    return float(profile["timestamp"].iloc[-1])


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _version(path: str | Path) -> int | None:
    """Part of the cache key, so a file rewritten in one process is read again."""
    return Path(path).stat().st_mtime_ns if Path(path).exists() else None


def _single(path: str) -> pd.DataFrame:
    with _lock:
        return _single_cached(path, _version(path))


@lru_cache(maxsize=None)
def _single_cached(path: str, _version: int | None) -> pd.DataFrame:
    if Path(path).suffix.lower() not in SINGLE_SUFFIXES:
        raise ValueError(
            f"{path} holds one profile per load; name the load as "
            f"'{path}{SELECTOR}load_<idx>'."
        )
    profile = _normalise(_read_table(Path(path), Path(path).suffix.lower()), path)
    print(f"Loaded timeseries: {len(profile)} rows from {path}")
    return profile


@lru_cache(maxsize=None)
def _bundle(path: str, _version: int | None) -> dict[str, pd.DataFrame]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"Load profile source {path} not found.")

    if source.is_dir() or source.suffix.lower() in FILE_BUNDLE_SUFFIXES:
        profiles = _file_bundle(source)
    elif source.suffix.lower() in WIDE_SUFFIXES:
        profiles = _wide_bundle(source)
    else:
        raise ValueError(
            f"{path} holds a single profile, not one per load; give it without "
            f"'{SELECTOR}load_<idx>'."
        )

    if not profiles:
        raise ValueError(f"{path} holds no load_<idx> profile.")
    print(f"Loaded {len(profiles)} load profiles from {path}")
    return profiles


def _read_table(source: Path | IO[bytes], suffix: str) -> pd.DataFrame:
    if suffix == ".feather":
        return pd.read_feather(source)
    return pd.read_csv(source)


def _file_bundle(source: Path) -> dict[str, pd.DataFrame]:
    """A folder or zip of ``load_<idx>.csv`` / ``load_<idx>.feather`` files."""
    if source.is_dir():
        members = [p.name for p in source.iterdir() if p.is_file()]
    else:
        with zipfile.ZipFile(source) as archive:
            members = [m for m in archive.namelist() if not m.endswith("/")]

    by_name: dict[str, str] = {}
    for member in members:
        base = member.rsplit("/", 1)[-1]
        if base.startswith(".") or member.startswith("__MACOSX/"):
            continue
        match = _MEMBER_NAME.fullmatch(base)
        if not match or base != member:
            raise ValueError(
                f"{source} holds '{member}', which is not a profile "
                f"load_<idx>.csv or load_<idx>.feather at its top level."
            )
        if match[1] in by_name:
            raise ValueError(
                f"{source} holds two profiles for {match[1]}: "
                f"'{by_name[match[1]]}' and '{member}'."
            )
        by_name[match[1]] = member

    profiles: dict[str, pd.DataFrame] = {}
    for name, member in sorted(by_name.items()):
        label = f"{source}/{member}"
        suffix = Path(member).suffix.lower()
        if source.is_dir():
            table = _read_table(source / member, suffix)
        else:
            with zipfile.ZipFile(source) as archive, archive.open(member) as f:
                table = _read_table(f, suffix)
        profiles[name] = _normalise(table, label)
    return profiles


def _wide_bundle(source: Path) -> dict[str, pd.DataFrame]:
    """An ``.xlsx``, ``.h5`` or ``.npz`` with a column per load."""
    active, reactive = _wide_tables(source)
    active = _with_timestamp_column(active, f"{source} {ACTIVE}")
    names = _profile_columns(active, f"{source} {ACTIVE}")

    if reactive is not None:
        reactive = _with_timestamp_column(reactive, f"{source} {REACTIVE}")
        if _profile_columns(reactive, f"{source} {REACTIVE}") != names:
            raise ValueError(
                f"{source}: {REACTIVE} must have exactly the load columns of "
                f"{ACTIVE}; leave it out altogether for zero reactive power."
            )
        if not active["timestamp"].equals(reactive["timestamp"]):
            raise ValueError(
                f"{source}: {REACTIVE} must have exactly the timestamps of {ACTIVE}."
            )

    profiles: dict[str, pd.DataFrame] = {}
    for name in names:
        table = pd.DataFrame({"timestamp": active["timestamp"], ACTIVE: active[name]})
        if reactive is not None:
            table[REACTIVE] = reactive[name]
        profiles[name] = _normalise(table, f"{source} column {name}")
    return profiles


def _wide_tables(source: Path) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """The active and (optional) reactive table of a wide bundle."""
    suffix = source.suffix.lower()

    if suffix == ".npz":
        return _npz_tables(source)

    if suffix == ".xlsx":
        sheets = pd.read_excel(source, sheet_name=None)
        parts = set(sheets)
    else:
        with pd.HDFStore(source, mode="r") as store:
            sheets = {
                key.lstrip("/"): cast(pd.DataFrame, store[key]) for key in store.keys()
            }
        parts = set(sheets)

    if ACTIVE not in parts:
        raise ValueError(
            f"{source} has no '{ACTIVE}'; it holds {sorted(parts) or 'nothing'}."
        )
    unknown = parts - {ACTIVE, REACTIVE}
    if unknown:
        raise ValueError(
            f"{source} holds {sorted(unknown)} besides {ACTIVE}/{REACTIVE}; "
            f"remove them so a misspelt part cannot be skipped unnoticed."
        )
    return sheets[ACTIVE], sheets.get(REACTIVE)


def _npz_tables(source: Path) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    with np.load(source, allow_pickle=False) as archive:
        arrays = {key: archive[key] for key in archive.files}

    missing = {"timestamp", "load_index", ACTIVE} - set(arrays)
    if missing:
        raise ValueError(f"{source} lacks the array(s) {sorted(missing)}.")
    unknown = set(arrays) - {"timestamp", "load_index", ACTIVE, REACTIVE}
    if unknown:
        raise ValueError(f"{source} holds unexpected array(s) {sorted(unknown)}.")

    timestamps, indices = arrays["timestamp"], arrays["load_index"]
    if timestamps.ndim != 1 or indices.ndim != 1:
        raise ValueError(f"{source}: 'timestamp' and 'load_index' must be 1-D.")
    if not np.issubdtype(indices.dtype, np.integer):
        raise ValueError(f"{source}: 'load_index' must hold integers.")

    columns = [profile_name(int(idx)) for idx in indices]
    if len(set(columns)) != len(columns):
        raise ValueError(f"{source}: 'load_index' repeats a load.")

    def table(part: str) -> pd.DataFrame:
        values = arrays[part]
        if values.shape != (len(timestamps), len(indices)):
            raise ValueError(
                f"{source}: '{part}' has shape {values.shape}, but 'timestamp' and "
                f"'load_index' make it {(len(timestamps), len(indices))}."
            )
        frame = pd.DataFrame(values, columns=columns)
        frame.insert(0, "timestamp", timestamps)
        return frame

    return table(ACTIVE), table(REACTIVE) if REACTIVE in arrays else None


def _with_timestamp_column(table: pd.DataFrame, label: str) -> pd.DataFrame:
    if "timestamp" not in table.columns and table.index.name == "timestamp":
        table = table.reset_index()
    if "timestamp" not in table.columns:
        raise ValueError(f"{label} has no 'timestamp' column.")
    return table


def _profile_columns(table: pd.DataFrame, label: str) -> list[str]:
    """The ``load_<idx>`` columns of a wide table; any other column is refused."""
    columns = [str(c) for c in table.columns if c != "timestamp"]
    stray = [c for c in columns if not _PROFILE_NAME.fullmatch(c)]
    if stray:
        raise ValueError(
            f"{label} has column(s) {stray}; every column but 'timestamp' must "
            f"be named load_<idx>."
        )
    if len(set(columns)) != len(columns):
        raise ValueError(f"{label} repeats a load column.")
    return sorted(columns, key=lambda c: int(c.split("_")[1]))


# ---------------------------------------------------------------------------
# Normalising
# ---------------------------------------------------------------------------


def _normalise(table: pd.DataFrame, label: str) -> pd.DataFrame:
    """Check a profile and put it on simulation-relative seconds."""
    renamed = [old for old in _RENAMED if old in table.columns]
    if renamed:
        raise ValueError(
            f"{label} has the old column(s) {renamed}; rename them to "
            f"{[_RENAMED[old] for old in renamed]}."
        )
    for column in ("timestamp", ACTIVE):
        if column not in table.columns:
            raise ValueError(f"{label} is missing the required '{column}' column.")

    profile = pd.DataFrame(
        {
            "timestamp": _epoch_seconds(table["timestamp"], label),
            ACTIVE: pd.to_numeric(table[ACTIVE], errors="coerce"),
            REACTIVE: (
                pd.to_numeric(table[REACTIVE], errors="coerce")
                if REACTIVE in table.columns
                else 0.0
            ),
        }
    )

    # A ragged sheet, or a typo in one cell, reads as NaN. Played back it would
    # publish NaN to the grid, and a coverage check on the timestamps alone
    # cannot see it.
    gaps = profile[profile.isna().any(axis=1)]
    if not gaps.empty:
        raise ValueError(
            f"{label} has {len(gaps)} empty or non-numeric value(s), the first in "
            f"the row for timestamp {table['timestamp'].iloc[gaps.index[0]]}."
        )

    profile = profile.sort_values("timestamp").reset_index(drop=True)
    first = float(profile["timestamp"].iloc[0])
    if first > _EPOCH_THRESHOLD_S:
        profile["timestamp"] = profile["timestamp"] - first
    return profile


def _epoch_seconds(timestamps: pd.Series, label: str) -> pd.Series:
    """Seconds since 1970 for numbers, ISO strings or datetime cells alike.

    Excel, HDF5 and Feather hand back datetime columns, often not in ns, so
    the conversion goes through a Timedelta rather than an integer cast, which
    would read microseconds as seconds.
    """
    if pd.api.types.is_numeric_dtype(timestamps):
        return timestamps.astype(float)

    try:
        stamps = pd.to_datetime(timestamps)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label} has timestamps that are not times: {exc}") from exc
    if stamps.dt.tz is not None:
        stamps = stamps.dt.tz_convert("UTC").dt.tz_localize(None)
    return (stamps - pd.Timestamp(0)) / pd.Timedelta(seconds=1)


def _summary(profiles: dict[str, pd.DataFrame]) -> str:
    names = list(profiles)
    shown = ", ".join(names[:10])
    return f"{len(names)} profile(s): {shown}{', ...' if len(names) > 10 else ''}"
