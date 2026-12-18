"""Every shape an ``electrical_load`` may take, read through ``profiles``."""

import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.profiles import (
    read_bundle,
    read_profile,
    source_shape_error,
)

TIMESTAMPS = [0, 3600, 7200]
# Distinct per load and per quantity, so a swapped column cannot pass.
ACTIVE = {3: [30.0, 31.0, 32.0], 7: [70.0, 71.0, 72.0]}
REACTIVE = {3: [3.0, 3.1, 3.2], 7: [7.0, 7.1, 7.2]}


def _wide(values: dict[int, list[float]]) -> pd.DataFrame:
    table = pd.DataFrame({f"load_{idx}": v for idx, v in values.items()})
    table.insert(0, "timestamp", TIMESTAMPS)
    return table


def _single(idx: int) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": TIMESTAMPS,
            "active_load": ACTIVE[idx],
            "reactive_load": REACTIVE[idx],
        }
    )


def _assert_profiles(source: Path) -> None:
    for idx in ACTIVE:
        profile = read_profile(f"{source}#load_{idx}")
        assert list(profile["timestamp"]) == TIMESTAMPS
        assert list(profile["active_load"]) == ACTIVE[idx]
        assert list(profile["reactive_load"]) == REACTIVE[idx]


def _write_xlsx(path: Path, sheets: dict[str, pd.DataFrame]) -> Path:
    with pd.ExcelWriter(path) as writer:
        for name, table in sheets.items():
            table.to_excel(writer, sheet_name=name, index=False)
    return path


def test_xlsx_sheets_give_each_load_its_columns(tmp_path: Path) -> None:
    source = _write_xlsx(
        tmp_path / "p.xlsx",
        {"active_load": _wide(ACTIVE), "reactive_load": _wide(REACTIVE)},
    )
    _assert_profiles(source)


def test_h5_keys_give_each_load_its_columns(tmp_path: Path) -> None:
    source = tmp_path / "p.h5"
    _wide(ACTIVE).to_hdf(source, key="active_load")
    _wide(REACTIVE).to_hdf(source, key="reactive_load")
    _assert_profiles(source)


def test_npz_arrays_give_each_load_its_columns(tmp_path: Path) -> None:
    source = tmp_path / "p.npz"
    np.savez(
        source,
        timestamp=np.array(TIMESTAMPS),
        load_index=np.array(list(ACTIVE)),
        active_load=np.array(list(ACTIVE.values())).T,
        reactive_load=np.array(list(REACTIVE.values())).T,
    )
    _assert_profiles(source)


@pytest.mark.parametrize("suffix", [".csv", ".feather"])
def test_folder_gives_each_load_its_file(tmp_path: Path, suffix: str) -> None:
    source = tmp_path / "profiles"
    source.mkdir()
    for idx in ACTIVE:
        _write(_single(idx), source / f"load_{idx}{suffix}")
    _assert_profiles(source)


@pytest.mark.parametrize("suffix", [".csv", ".feather"])
def test_zip_gives_each_load_its_file(tmp_path: Path, suffix: str) -> None:
    source = tmp_path / "profiles.zip"
    with zipfile.ZipFile(source, "w") as archive:
        for idx in ACTIVE:
            member = tmp_path / f"load_{idx}{suffix}"
            _write(_single(idx), member)
            archive.write(member, member.name)
    _assert_profiles(source)


def _write(table: pd.DataFrame, path: Path) -> None:
    if path.suffix == ".feather":
        table.to_feather(path)
    else:
        table.to_csv(path, index=False)


def test_feather_alone_is_one_profile_like_a_csv(tmp_path: Path) -> None:
    source = tmp_path / "one.feather"
    _single(3).to_feather(source)
    assert list(read_profile(str(source))["active_load"]) == ACTIVE[3]


def test_missing_reactive_part_is_zero(tmp_path: Path) -> None:
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": _wide(ACTIVE)})
    assert (read_profile(f"{source}#load_7")["reactive_load"] == 0.0).all()


def test_excel_datetime_cells_become_seconds_from_the_start(tmp_path: Path) -> None:
    table = _wide(ACTIVE)
    table["timestamp"] = pd.date_range("2024-03-01", periods=3, freq="h")
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": table})
    assert list(read_profile(f"{source}#load_3")["timestamp"]) == TIMESTAMPS


def test_an_empty_cell_is_refused(tmp_path: Path) -> None:
    table = _wide(ACTIVE)
    table.loc[2, "load_7"] = None
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": table})
    with pytest.raises(ValueError, match="column load_7 has 1 empty"):
        read_bundle(source)


def test_a_column_not_named_after_a_load_is_refused(tmp_path: Path) -> None:
    table = _wide(ACTIVE).rename(columns={"load_7": "Load 7"})
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": table})
    with pytest.raises(ValueError, match="'Load 7'"):
        read_bundle(source)


def test_a_misspelt_sheet_is_refused(tmp_path: Path) -> None:
    source = _write_xlsx(
        tmp_path / "p.xlsx",
        {"active_load": _wide(ACTIVE), "reactive_laod": _wide(REACTIVE)},
    )
    with pytest.raises(ValueError, match="reactive_laod"):
        read_bundle(source)


def test_reactive_must_cover_the_same_loads(tmp_path: Path) -> None:
    source = _write_xlsx(
        tmp_path / "p.xlsx",
        {"active_load": _wide(ACTIVE), "reactive_load": _wide({3: REACTIVE[3]})},
    )
    with pytest.raises(ValueError, match="exactly the load columns"):
        read_bundle(source)


def test_npz_shape_mismatch_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "p.npz"
    np.savez(
        source,
        timestamp=np.array(TIMESTAMPS),
        load_index=np.array([3, 7]),
        active_load=np.zeros((3, 3)),
    )
    with pytest.raises(ValueError, match="shape"):
        read_bundle(source)


def test_two_files_for_one_load_are_refused(tmp_path: Path) -> None:
    source = tmp_path / "profiles"
    source.mkdir()
    _write(_single(3), source / "load_3.csv")
    _write(_single(3), source / "load_3.feather")
    with pytest.raises(ValueError, match="two profiles for load_3"):
        read_bundle(source)


def test_a_stray_file_in_a_folder_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "profiles"
    source.mkdir()
    _write(_single(3), source / "load_3.csv")
    _write(_single(7), source / "house_7.csv")
    with pytest.raises(ValueError, match="house_7.csv"):
        read_bundle(source)


def test_a_load_without_a_profile_names_what_there_is(tmp_path: Path) -> None:
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": _wide(ACTIVE)})
    with pytest.raises(ValueError, match="no profile 'load_5'.*load_3, load_7"):
        read_profile(f"{source}#load_5")


def test_a_bundle_needs_a_load(tmp_path: Path) -> None:
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": _wide(ACTIVE)})
    with pytest.raises(ValueError, match="one profile per load"):
        read_profile(str(source))


def test_a_bundle_is_parsed_once_and_shared(tmp_path: Path) -> None:
    source = _write_xlsx(tmp_path / "p.xlsx", {"active_load": _wide(ACTIVE)})
    assert read_profile(f"{source}#load_3") is read_profile(f"{source}#load_3")


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("p.csv", True),
        ("p.feather", True),
        ("p.zip", True),
        ("p.xlsx", True),
        ("p.h5", True),
        ("p.npz", True),
        ("profiles", True),
        ("p.parquet", False),
    ],
)
def test_source_shape(name: str, ok: bool) -> None:
    assert (source_shape_error(name) is None) == ok
