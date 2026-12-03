"""Does a running house with the cube behave like one R and one C over time?

test_rc_cube.py checks OCHRE's matrices. Here the cube is a real `Dwelling`, stepped
hour by hour at a constant 0 C outdoors, with the heating set from outside:

1. hold 20 C until steady: the heat the house needs is 20 K / R;
2. switch the heating off: the indoor temperature falls like exp(-t / (R*C)).

The steady check runs twice, without and with the schedule's heat gains (occupants,
lighting): the gains must take over part of the heat pump's work and leave the heat
loss as it is.

The decay is not an exact exponential. The walls are several layers, so the air cools
faster at first than one lump would. The gap grows with the share of C that sits in the
walls: the time to fall to half comes out 3 percent short when the walls hold about a
fifth of C, and 13 percent short when they hold nearly half. C is measured as the heat
stored at rest, not on the decay, so some gap is expected; the tolerances below sit just
above what is measured, so a larger gap fails.
"""

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("ochre")
import rc_cube  # noqa: E402
from test_rc_cube import BUNDLED_SCHEDULE, cube_dwelling  # noqa: E402

SETPOINT_C = 20.0
OFF_SETPOINT_C = -30.0  # far below the outdoor air, so the heat pump never starts
HOLD_H = 72
DECAY_H = 72
STEP_H = 1

# (R in K/W, C in J/K, volume in m3). The last has the most capacity in its walls
# (47 % of C), so it is the one closest to the limit of what the cube can reach.
CASES = [(0.005, 3.0e7, 400.0), (0.002, 8.0e7, 800.0), (0.004, 1.5e7, 250.0)]

STEADY_TOLERANCE = 0.01  # measured 0.03 %
GAINS_TOLERANCE = 0.05  # of the gain itself, which is only 1 to 3 % of the heat
DECAY_MAX_DEVIATION_K = 1.5  # measured 0.5 K, and 1.4 K in the case with most wall mass
HALF_TIME_TOLERANCE = 0.15  # measured 3 %, and 13 % in the case with most wall mass


@dataclass
class Run:
    resistance: float
    capacitance: float
    heat_w: np.ndarray  # heat the heat pump delivers while holding the setpoint
    gain_w: np.ndarray  # the schedule's internal heat gains
    indoor_c: np.ndarray  # indoor temperature while holding the setpoint
    decay_c: np.ndarray  # indoor temperature after the heating is off
    decay_heat_w: np.ndarray  # heat pump output after the heating is off


@dataclass
class Runs:
    """The same case without and with the schedule's heat gains."""

    without_gains: Run
    with_gains: Run


def _schedule_without_gains(tmp_path) -> str:
    schedule = pd.read_csv(BUNDLED_SCHEDULE)
    schedule[["occupants", "lighting_interior"]] = 0.0
    path = tmp_path / "no_gains.csv"
    schedule.to_csv(path, index=False)
    return str(path)


def _simulate(case: tuple[float, float, float], tmp_path, gains: bool) -> Run:
    resistance, capacitance, volume = case
    # A heat pump twice the size needed, so it can always hold the setpoint.
    cube = rc_cube.rc_cube(
        resistance, capacitance, volume, heating_capacity_w=2 * SETPOINT_C / resistance
    )
    dwelling = cube_dwelling(
        cube,
        tmp_path,
        duration=dt.timedelta(hours=HOLD_H + DECAY_H + 1),
        time_res=dt.timedelta(hours=STEP_H),
        schedule_file=None if gains else _schedule_without_gains(tmp_path),
        verbosity=6,  # the status only has heat flows from this level on
    )
    heat, gain, indoor = [], [], []
    for _ in range(HOLD_H // STEP_H):
        status = dwelling.update(
            control_signal={"HVAC Heating": {"Setpoint": SETPOINT_C}}
        )
        heat.append(status["HVAC Heating Delivered (W)"])
        gain.append(status["Internal Heat Gain - Indoor (W)"])
        indoor.append(status["Temperature - Indoor (C)"])
    decay, decay_heat = [], []
    for _ in range(DECAY_H // STEP_H):
        status = dwelling.update(
            control_signal={"HVAC Heating": {"Setpoint": OFF_SETPOINT_C}}
        )
        decay.append(status["Temperature - Indoor (C)"])
        decay_heat.append(status["HVAC Heating Delivered (W)"])
    return Run(
        resistance,
        capacitance,
        np.array(heat),
        np.array(gain),
        np.array(indoor),
        np.array(decay),
        np.array(decay_heat),
    )


@pytest.fixture(scope="module", params=CASES, ids=lambda case: f"R={case[0]}")
def runs(request, tmp_path_factory) -> Runs:
    return Runs(
        without_gains=_simulate(request.param, tmp_path_factory.mktemp("a"), False),
        with_gains=_simulate(request.param, tmp_path_factory.mktemp("b"), True),
    )


def _last_day(values: np.ndarray) -> np.ndarray:
    return values[-24 // STEP_H :]


def test_holding_the_setpoint_takes_one_over_r_of_heat(runs: Runs) -> None:
    run = runs.without_gains

    assert not run.gain_w.any(), "this run is meant to have no internal gains"
    assert _last_day(run.indoor_c).mean() == pytest.approx(SETPOINT_C, abs=0.05)
    assert _last_day(run.heat_w).mean() == pytest.approx(
        SETPOINT_C / run.resistance, rel=STEADY_TOLERANCE
    )


def test_internal_gains_take_over_heat_pump_work_and_leave_the_loss_alone(
    runs: Runs,
) -> None:
    without, with_gains = runs.without_gains, runs.with_gains
    gains = _last_day(with_gains.gain_w).mean()

    assert gains > 0, "the schedule gave no heat gains, so this checks nothing"
    # the heat pump does less by the amount of the gains ...
    saved = _last_day(without.heat_w).mean() - _last_day(with_gains.heat_w).mean()
    assert saved == pytest.approx(gains, rel=GAINS_TOLERANCE)
    # ... so heat plus gains is the same loss as before: 20 K / R
    assert _last_day(with_gains.heat_w + with_gains.gain_w).mean() == pytest.approx(
        SETPOINT_C / with_gains.resistance, rel=STEADY_TOLERANCE
    )


def test_the_indoor_temperature_decays_like_one_r_and_c(runs: Runs) -> None:
    run = runs.without_gains
    hours = np.arange(1, len(run.decay_c) + 1) * STEP_H
    time_constant_s = run.resistance * run.capacitance
    one_lump = SETPOINT_C * np.exp(-hours * 3600 / time_constant_s)

    assert not run.decay_heat_w.any(), "the heat pump should be off during the decay"
    assert np.abs(run.decay_c - one_lump).max() < DECAY_MAX_DEVIATION_K

    half_in_hours = hours[np.argmax(run.decay_c <= SETPOINT_C / 2)]
    assert run.decay_c[-1] < SETPOINT_C / 2, "the decay never reached half"
    assert half_in_hours == pytest.approx(
        time_constant_s * math.log(2) / 3600, rel=HALF_TIME_TOLERANCE
    )
