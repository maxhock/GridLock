"""Alignment: one value per step, nothing invented."""

from datetime import datetime

import numpy as np
import pytest

from gridlock.clock import Clock
from gridlock.manifests import Column, Field
from gridlock.series import SeriesSource, align_series, write_series

HOURS = Clock(datetime(2023, 1, 1), 3600, 3)
QUARTERS = Clock(datetime(2023, 1, 1), 900, 8)
SPEC = Field(
    "series",
    columns={"p": Column("W", required=True), "k": Column("", default=2)},
)


def align(tmp_path, text, clock=HOURS, forecast=0, **options):
    path = tmp_path / f"{abs(hash(text))}.csv"
    path.write_text(text)
    source = SeriesSource(path, {"p": "p"}, **options)
    return align_series(source, SPEC, clock, forecast)


def test_coarse_data_is_held_and_defaults_fill_a_column(tmp_path):
    table = align(tmp_path, "time,p\n0,100.1\n3600,7.3\n", QUARTERS)
    assert list(table["p"]) == [100.1] * 4 + [7.3] * 4
    assert list(table["k"]) == [2] * 8


def test_fine_data_is_averaged_and_energy_kept(tmp_path):
    rows = "".join(f"{900 * i},{i * i}\n" for i in range(12))
    table = align(tmp_path, "time,p\n" + rows)
    squares = np.arange(12.0) ** 2
    assert list(table["p"]) == pytest.approx(squares.reshape(3, 4).mean(axis=1))


def test_values_are_weighted_by_how_long_they_hold(tmp_path):
    # 10 for 15 minutes, 30 for 90 minutes, 0 for the rest.
    text = "time,p\n0,10\n900,30\n6300,0\n10800,5\n"
    assert list(align(tmp_path, text)["p"]) == pytest.approx([25, 22.5, 0])


def test_only_the_window_of_the_run_is_used(tmp_path):
    rows = "".join(f"2023-01-01T{h:02}:00:00,{h}\n" for h in range(24))
    clock = Clock(datetime(2023, 1, 1, 5), 3600, 2)
    table = align(tmp_path, "time,p\n" + rows, clock, forecast=3)
    assert list(table["p"]) == [5, 6, 7, 8]


def test_align_start_moves_the_first_row_onto_the_start(tmp_path):
    text = "time,p\n2019-06-01 00:00,1\n2019-06-01 01:00,2\n2019-06-01 02:00,3\n"
    assert list(align(tmp_path, text, align_start=True)["p"]) == [1, 2, 3]
    with pytest.raises(ValueError, match="covers 2019-06-01T00:00:00 to 2019-06-01T03"):
        align(tmp_path, text)


def test_missing_coverage_names_both_windows(tmp_path):
    text = "time,p\n0,1\n3600,2\n"
    with pytest.raises(
        ValueError,
        match="covers 2023-01-01T00:00:00 to 2023-01-01T02:00:00, but the run needs "
        "2023-01-01T00:00:00 to 2023-01-01T04:00:00, "
        r"1 step\(s\) past its end for the forecast",
    ):
        align(tmp_path, text, forecast=2)
    with pytest.raises(ValueError, match="covers 2023-01-01T00:15:00"):
        align(tmp_path, "time,p\n900,1\n36000,2\n")


def test_a_forecast_of_the_current_step_needs_nothing_beyond_the_run(tmp_path):
    text = "time,p\n0,1\n3600,2\n7200,3\n"
    assert list(align(tmp_path, text, forecast=1)["p"]) == [1, 2, 3]
    with pytest.raises(ValueError, match="1 step"):
        align(tmp_path, text, forecast=2)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("when,p\n0,1\n1,1\n", "has no 'time' column"),
        ("time,p\n0,1\n", "at least two rows"),
        ("time,p\n0,1\n0,1\n", "times do not increase in data row 2"),
        ("time,p\n0,1\n3600,\n7200,1\n", "no number in data row 2"),
        ("time,p\nmonday,1\ntuesday,1\n", "is not ISO 8601"),
        ("time,p\n2023-01-01T00:00Z,1\n2023-01-02T00:00Z,1\n", "UTC offset"),
    ],
)
def test_broken_files(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        align(tmp_path, text)


def test_the_factor_converts_units_and_equal_tables_share_a_file(tmp_path):
    text = "time,p\n0,1\n36000,2\n"
    table = align(tmp_path, text, factor=1000.0)
    assert list(table["p"]) == [1000, 1000, 1000]
    first, second = (write_series(table, tmp_path / "s") for _ in range(2))
    assert first == second
    assert first.read_text().splitlines()[:2] == ["p,k", "1000.0,2"]
