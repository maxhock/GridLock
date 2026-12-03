"""The whole case: HEMS, envelope and battery together, in both modes."""

import pytest

from play import run
from steplog import Trace
from strategy import BandStrategy


def test_iterating_settles_in_two_rounds_and_holds_the_target() -> None:
    rows = run(BandStrategy(350, 350), "iterate", steps=6)

    for row in rows:
        assert row.report.settled
        assert row.report.rounds == 2
        # the base load is low in these hours, so the battery can always make up
        assert row.report.total_w == pytest.approx(350)


def test_the_grid_total_is_house_plus_battery() -> None:
    for row in run(BandStrategy(350, 350), "iterate", steps=24):
        report = row.report
        assert report.total_w == pytest.approx(report.house_w + report.battery_w)


def test_a_battery_that_cannot_keep_up_is_reported_as_it_is() -> None:
    """In the evening peak the 1 kW battery cannot hold 350 W: the grid sees the rest."""
    rows = run(BandStrategy(350, 350), "iterate", steps=24)

    evening = rows[19].report  # 2500 W house
    assert evening.settled
    assert evening.battery_w >= -1000
    assert evening.total_w > 350


def test_lag_mode_never_settles_and_reports_old_data() -> None:
    rows = run(BandStrategy(350, 350), "lag", steps=6)

    assert not any(row.report.settled for row in rows)
    assert all(row.report.rounds == 1 for row in rows)
    # the first step has not heard from anyone yet
    assert rows[0].report.total_w == 0


def test_lag_mode_misses_the_target_where_iterating_holds_it() -> None:
    iterate = run(BandStrategy(350, 350), "iterate", steps=24)
    lag = run(BandStrategy(350, 350), "lag", steps=24)

    def miss(rows) -> float:
        return sum(abs(r.report.total_w - 350) for r in rows[2:])

    assert miss(lag) > miss(iterate)


def test_the_trace_shows_the_lag_of_what_was_read() -> None:
    lines: list[str] = []

    run(BandStrategy(350, 350), "lag", steps=3, trace=Trace(lines.append))

    stale = [line for line in lines if "STALE" in line]
    assert stale
    assert any("lag=3600s STALE" in line for line in stale)
    assert any("| settle |" in line and "ack=MISSING" in line for line in lines)


def test_the_trace_of_an_iterated_step_ends_in_a_settled_report() -> None:
    lines: list[str] = []

    run(BandStrategy(350, 350), "iterate", steps=2, trace=Trace(lines.append))

    step_one = [line for line in lines if line.startswith("t=3600")]
    assert any("| settle |" in line and "ack=OK" in line for line in step_one)
    assert step_one[-1].endswith("grid 350 W = house 300 + battery 50")
