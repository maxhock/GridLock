"""rc_cube without OCHRE: the numbers it writes. OCHRE's reading of them is checked in
federates/ochre_house/test_rc_cube.py."""

import xml.etree.ElementTree as ET

import pytest

import rc_cube
from rc_cube import NS, RcCubeError, rc_cube as build

R, C, V = 0.005, 3e7, 400.0


def _values(hpxml: str, tag: str) -> list[float]:
    root = ET.fromstring(hpxml)
    nodes = list(root.iter(f"{{{NS}}}{tag}"))
    assert all(node.text is not None for node in nodes), f"empty <{tag}> in the HPXML"
    return [float(node.text or "") for node in nodes]


def test_faces_are_sized_by_heat_loss_not_by_volume() -> None:
    areas = _values(build(R, C, V).hpxml, "Area")

    assert len(areas) == 6  # four walls, roof, floor
    assert sum(areas) / rc_cube.M2_TO_FT2 == pytest.approx(rc_cube.FACE_R_TOTAL_SI / R)
    assert max(areas) == pytest.approx(min(areas))


def test_a_lower_resistance_means_more_envelope() -> None:
    small = sum(_values(build(0.01, C, V).hpxml, "Area"))
    large = sum(_values(build(0.005, C, V).hpxml, "Area"))

    assert large == pytest.approx(2 * small)


def test_every_face_gets_the_fixed_construction() -> None:
    r_values = _values(build(R, C, V).hpxml, "AssemblyEffectiveRValue")

    assert len(r_values) == 6
    assert r_values == [pytest.approx(rc_cube.FACE_R_ASM_SI * rc_cube.RSI_TO_RIMP)] * 6


def test_the_volume_is_the_one_given() -> None:
    volume_ft3 = _values(build(R, C, V).hpxml, "ConditionedBuildingVolume")

    assert volume_ft3 == [pytest.approx(V * rc_cube.M3_TO_FT3)]


def test_walls_and_zone_together_make_up_the_capacitance() -> None:
    cube = build(R, C, V)
    multiplier = cube.thermal_mass_multiplier
    fixed = rc_cube.ENVELOPE_J_PER_K_M2 * rc_cube.envelope_area_m2(R)

    assert fixed + rc_cube.zone_capacitance_j_per_k(V, multiplier) == pytest.approx(C)


def test_the_multiplier_goes_to_the_indoor_zone() -> None:
    cube = build(R, C, V)

    zones = cube.dwelling_args["Envelope"]["zones"]
    assert zones == {
        "Indoor": {"Thermal Mass Multiplier": cube.thermal_mass_multiplier}
    }


def test_radiation_is_linear_so_the_measured_r_is_the_running_r() -> None:
    envelope = build(R, C, V).dwelling_args["Envelope"]

    assert envelope["internal_radiation_method"] == "linear"
    assert envelope["external_radiation_method"] == "linear"


def test_a_capacitance_below_what_the_walls_hold_is_refused() -> None:
    with pytest.raises(RcCubeError, match="below what an envelope"):
        build(R, 1e6, V)


@pytest.mark.parametrize("args", [(0, C, V), (R, -1, V), (R, C, 0)])
def test_nonpositive_inputs_are_refused(args: tuple[float, float, float]) -> None:
    with pytest.raises(RcCubeError, match="must be positive"):
        build(*args)


def test_the_heat_pump_is_a_standard_german_one_unless_asked_otherwise() -> None:
    hpxml = build(R, C, V).hpxml

    assert _values(hpxml, "HeatingCapacity") == [pytest.approx(10_000 * 3.412142)]


def test_heat_pump_size_and_setpoint_can_be_set() -> None:
    hpxml = build(R, C, V, heating_capacity_w=5000, setpoint_c=21).hpxml

    assert _values(hpxml, "HeatingCapacity") == [pytest.approx(5000 * 3.412142)]
    assert _values(hpxml, "SetpointTempHeatingSeason") == [pytest.approx(69.8)]


# What the infdb stage's `rc_from_volume` (databases/infdb/src/rc_defaults.py) gives for
# these volumes: (volume m3, R K/W, C J/K). Kept as numbers because this image has no
# access to that module; they only stand for "the size of a fallback house".
FALLBACK_SIZED = [
    (100.0, 0.008304760450560819, 6600000.0),
    (250.0, 0.004292064218698782, 16500000.0),
    (600.0, 0.00225498587802464, 39600000.0),
    (1500.0, 0.0011312499564155238, 99000000.0),
    (5000.0, 0.0004437485452860617, 330000000.0),
]


@pytest.mark.parametrize("volume,resistance,capacitance", FALLBACK_SIZED)
def test_fallback_sized_buildings_can_be_built(
    volume: float, resistance: float, capacitance: float
) -> None:
    build(resistance, capacitance, volume)


def test_a_building_lighter_than_its_own_walls_is_refused_and_says_so() -> None:
    # R 0.005 K/W needs about 220 m2 of faces, which hold 5.7e6 J/K on their own.
    with pytest.raises(RcCubeError, match="below what an envelope"):
        build(0.005, 2e6, 400.0)
