"""Does OCHRE see the R and C that rc_cube asked for?

rc_cube writes an HPXML cube for one resistance and one capacitance (see its module
docstring). OCHRE snaps R-values to a catalogue and adds its own interior mass, so the
constants in rc_cube are measured here, against OCHRE's own state-space model of the
envelope: no weather and no heating, just its matrices.

Effective R is the indoor temperature rise per watt of heat put into the indoor zone
at rest, with the outdoor air at 0. Effective C is the heat stored per kelvin of
indoor rise at rest, so R times C is the model's mean settling time. A drift in
either means an OCHRE upgrade changed its constructions: re-measure and update the
constants in rc_cube.py.

`rc_cube.py` sits next to this test, in this federate's directory, so the constants and
the OCHRE version they were measured with are pinned together.
"""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("ochre")
import rc_cube  # noqa: E402
from ochre import Dwelling  # noqa: E402
from ochre.utils import default_input_path  # noqa: E402

AMBIENT_C = 0.0
# Days of weather written for a run; it has to cover the run plus OCHRE's warm-up.
WEATHER_DAYS = 10
BUNDLED_SCHEDULE = f"{default_input_path}/Input Files/bldg0112631_schedule.csv"
R_TOLERANCE = 0.02
C_TOLERANCE = 0.03

# (R in K/W, C in J/K, volume in m3): from a small flat to a large house.
CASES = [
    (0.010, 2.0e7, 150.0),
    (0.005, 3.0e7, 400.0),
    (0.004, 1.5e7, 250.0),
    (0.002, 8.0e7, 800.0),
    # What `rc_from_volume` (infdb stage) gives for a 400 m3 building.
    (0.003039, 2.64e7, 400.0),
]


def cube_dwelling(
    cube: "rc_cube.RcCube",
    tmp_path,
    *,
    duration: dt.timedelta = dt.timedelta(hours=6),
    time_res: dt.timedelta = dt.timedelta(minutes=15),
    schedule_file: str | None = None,
    verbosity: int = 1,
) -> Dwelling:
    """The cube as a Dwelling at a constant outdoor temperature, no sun, no wind."""
    index = pd.date_range(
        "2018-01-01", periods=24 * 4 * WEATHER_DAYS, freq="15min", name="Time"
    )
    weather = pd.DataFrame(
        {
            "temp_air": AMBIENT_C,
            "relative_humidity": 0.5,
            "pressure": 101.3,
            "ghi": 0.0,
            "dni": 0.0,
            "dhi": 0.0,
            "wind_speed": 0.0,
            "sky_temperature": AMBIENT_C,
        },
        index=index,
    )
    weather.to_csv(tmp_path / "weather.csv")
    (tmp_path / "cube.xml").write_text(cube.hpxml)
    return Dwelling(
        name="rc-cube",
        start_time=index[0].to_pydatetime(),
        time_res=time_res,
        duration=duration,
        initialization_time=dt.timedelta(hours=1),
        hpxml_file=str(tmp_path / "cube.xml"),
        hpxml_schedule_file=schedule_file or BUNDLED_SCHEDULE,
        weather_file=str(tmp_path / "weather.csv"),
        weather_metadata={
            "latitude": 48.14,
            "longitude": 11.58,
            "timezone": 1,
            "elevation": 500,
        },
        **{"Mains Temperature (C)": AMBIENT_C, "Ground Temperature (C)": AMBIENT_C},
        **cube.dwelling_args,
        verbosity=verbosity,
        save_results=False,
    )


def effective_rc(envelope) -> tuple[float, float, float]:
    """R (K/W), C (J/K) and the slowest time constant (s) of the envelope's model."""
    a, b = np.asarray(envelope.A_c), np.asarray(envelope.B_c)
    states = list(envelope.state_names)
    heat_input = list(envelope.input_names).index("H_LIV")
    at_rest = -np.linalg.solve(a, b[:, heat_input])
    indoor = at_rest[states.index("T_LIV")]
    capacitances = np.asarray(envelope.capacitances, dtype=float)
    assert len(capacitances) == len(states), "capacitances no longer match the states"
    stored = float((capacitances * at_rest).sum())
    return indoor, stored / indoor, -1 / np.linalg.eigvals(a).real.max()


@pytest.mark.parametrize("resistance,capacitance,volume", CASES)
def test_ochre_sees_the_requested_r_and_c(
    resistance: float, capacitance: float, volume: float, tmp_path
) -> None:
    cube = rc_cube.rc_cube(resistance, capacitance, volume)

    r_eff, c_eff, tau = effective_rc(cube_dwelling(cube, tmp_path).envelope)

    assert r_eff == pytest.approx(resistance, rel=R_TOLERANCE)
    assert c_eff == pytest.approx(capacitance, rel=C_TOLERANCE)
    # The slowest mode is slower than R*C when heat soaks into the walls, never faster.
    assert 0.8 * resistance * capacitance < tau < 1.6 * resistance * capacitance
