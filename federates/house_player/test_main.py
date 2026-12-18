"""Unit tests for the load-player federate's pure helpers."""

import pandas as pd
import pytest

import main
from src.load_player import lookup_power
from src.profiles import read_profile


def _write_csv(tmp_path, rows: str) -> str:
    path = tmp_path / "profile.csv"
    path.write_text(rows)
    return str(path)


def test_read_profile_requires_timestamp_column(tmp_path) -> None:
    path = _write_csv(tmp_path, "active_load\n100\n")

    with pytest.raises(ValueError, match="timestamp"):
        read_profile(path)


def test_read_profile_requires_active_load_column(tmp_path) -> None:
    path = _write_csv(tmp_path, "timestamp\n0\n")

    with pytest.raises(ValueError, match="active_load"):
        read_profile(path)


@pytest.mark.parametrize(
    "header", ["timestamp,base_load", "timestamp,active_load,reactive_power"]
)
def test_read_profile_refuses_the_old_column_names(tmp_path, header) -> None:
    path = _write_csv(
        tmp_path, f"{header}\n" + ",".join(["0"] * (header.count(",") + 1))
    )

    with pytest.raises(ValueError, match="old column"):
        read_profile(path)


def test_read_profile_defaults_reactive_power_to_zero(tmp_path) -> None:
    path = _write_csv(tmp_path, "timestamp,active_load\n0,100\n3600,200\n")

    df = read_profile(path)

    assert (df["reactive_load"] == 0.0).all()


def test_read_profile_keeps_reactive_power_when_present(tmp_path) -> None:
    path = _write_csv(
        tmp_path, "timestamp,active_load,reactive_load\n0,100,10\n3600,200,20\n"
    )

    df = read_profile(path)

    assert list(df["reactive_load"]) == [10.0, 20.0]


def test_read_profile_sorts_by_timestamp(tmp_path) -> None:
    path = _write_csv(tmp_path, "timestamp,active_load\n3600,200\n0,100\n")

    df = read_profile(path)

    assert list(df["timestamp"]) == [0, 3600]
    assert list(df["active_load"]) == [100.0, 200.0]


def test_read_profile_converts_iso_timestamps(tmp_path) -> None:
    path = _write_csv(
        tmp_path,
        "timestamp,active_load\n2024-01-01T01:00:00,200\n2024-01-01T00:00:00,100\n",
    )

    df = read_profile(path)

    assert list(df["timestamp"]) == [0, 3600]


def test_read_profile_normalizes_epoch_offset(tmp_path) -> None:
    # Two hourly samples starting at a real Unix epoch timestamp.
    epoch_start = 1_700_000_000
    path = _write_csv(
        tmp_path,
        f"timestamp,active_load\n{epoch_start},100\n{epoch_start + 3600},200\n",
    )

    df = read_profile(path)

    assert list(df["timestamp"]) == [0, 3600]


def test_read_profile_leaves_small_relative_timestamps_untouched(tmp_path) -> None:
    path = _write_csv(tmp_path, "timestamp,active_load\n0,100\n3600,200\n7200,300\n")

    df = read_profile(path)

    assert list(df["timestamp"]) == [0, 3600, 7200]


def _series() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": [0, 3600, 7200],
            "active_load": [100.0, 200.0, 300.0],
            "reactive_load": [10.0, 20.0, 30.0],
        }
    )


def test_lookup_power_before_first_sample_holds_first_row() -> None:
    p, q = lookup_power(_series(), -100.0)

    assert (p, q) == (100.0, 10.0)


def test_lookup_power_exact_match() -> None:
    p, q = lookup_power(_series(), 3600.0)

    assert (p, q) == (200.0, 20.0)


def test_lookup_power_holds_previous_sample_between_steps() -> None:
    p, q = lookup_power(_series(), 5000.0)

    assert (p, q) == (200.0, 20.0)


def test_lookup_power_after_last_sample_holds_last_row() -> None:
    p, q = lookup_power(_series(), 100_000.0)

    assert (p, q) == (300.0, 30.0)


def test_parse_args_pairs_repeated_players_in_order(monkeypatch) -> None:
    argv = "main.py --scenario S --federate_name a --timeseries a.csv "
    argv += "--federate_name b --timeseries b.csv"
    monkeypatch.setattr("sys.argv", argv.split())

    args = main.parse_args()

    assert list(zip(args.federate_name, args.timeseries)) == [
        ("a", "a.csv"),
        ("b", "b.csv"),
    ]


def test_parse_args_refuses_unpaired_timeseries(monkeypatch) -> None:
    argv = "main.py --scenario S --federate_name a --federate_name b "
    argv += "--timeseries a.csv"
    monkeypatch.setattr("sys.argv", argv.split())

    with pytest.raises(SystemExit):
        main.parse_args()
