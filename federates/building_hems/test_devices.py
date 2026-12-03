import pytest

from devices import Battery

HOUR = 3600


def battery() -> Battery:
    return Battery(capacity_kwh=2, max_power_w=1000, step_s=HOUR)


def test_battery_meets_a_request_within_its_limits_and_echoes_it() -> None:
    state = battery().answer(0, 500)

    assert state.requested_w == 500
    assert state.power_w == 500
    assert state.soc > 0.5


def test_battery_cuts_a_request_above_its_power_limit() -> None:
    state = battery().answer(0, 7000)

    assert state.requested_w == 7000
    assert state.power_w == 1000


def test_battery_discharge_lowers_the_soc() -> None:
    state = battery().answer(0, -500)

    assert state.power_w == -500
    assert state.soc < 0.5


def test_answering_again_in_one_step_does_not_charge_twice() -> None:
    b = battery()

    b.answer(0, 1000)
    b.answer(0, 500)
    b.commit()

    assert b.soc == pytest.approx(0.5 + 500 * 0.9**0.5 * HOUR / (2 * 3.6e6))


def test_an_answer_that_is_never_committed_changes_nothing() -> None:
    b = battery()

    b.answer(0, 1000)

    assert b.soc == 0.5


def test_battery_stops_charging_when_full() -> None:
    b = battery()
    powers = []
    for step in range(4):
        powers.append(b.answer(step * HOUR, 1000).power_w)
        b.commit()

    assert powers[0] == 1000
    assert 0 < powers[1] < 1000  # only the rest fits
    assert powers[-1] == pytest.approx(0, abs=1e-6)
    assert b.soc == pytest.approx(1.0)


def test_battery_stops_discharging_when_empty() -> None:
    b = battery()
    for step in range(5):
        state = b.answer(step * HOUR, -1000)
        b.commit()

    assert state.power_w == pytest.approx(0, abs=1e-6)
    assert b.soc == pytest.approx(0.0, abs=1e-9)


def test_state_reports_what_the_next_step_can_do() -> None:
    state = battery().answer(0, 0)

    assert state.max_charge_w == 1000
    # half of 2 kWh is 1 kWh, and only sqrt(0.9) of it comes back out in one hour
    assert state.max_discharge_w == pytest.approx(1000 * 0.9**0.5)
