"""An OCHRE house from one resistance and one capacitance: the equivalent cube.

InfDB's ro-heat tool describes a building by a single R (K/W) and C (J/K). OCHRE
builds its envelope from HPXML, so a lumped R and C cannot go in directly. This module
writes an HPXML cube, six equal faces on the outdoor air, that behaves like that R and C.

OCHRE does not take an R-value as given: it picks the closest row of a catalogue of
real constructions, so the heat loss per m2 can only take a few values. The cube
therefore fixes one construction (``FACE_R_ASM_SI``) and gets its heat loss from the
**area** of the faces, ``area = FACE_R_TOTAL_SI / R``. That makes the cube's size
a result of R, not of the building's volume; the volume only sets the air capacity.
The capacity is made up with OCHRE's "Thermal Mass Multiplier" of the indoor zone,
which is a `Dwelling` argument, not an HPXML field, so `rc_cube` returns both.

The cube only has the R and C asked for when it runs with `RcCube.dwelling_args`:
they set the capacity and OCHRE's radiation to "linear". A Dwelling built from the HPXML
alone runs in OCHRE's default radiation mode and loses about 10 percent less heat than the
R asked for (3.6 kW instead of 4.0 kW at R = 0.005 K/W, measured 2026-12-02).

Of the constants below, two are measured and one is chosen. The measured ones are
checked against OCHRE's own state-space model in ``test_rc_cube.py`` and against a
running Dwelling in ``test_rc_cube_time.py``, so an OCHRE upgrade that changes them
fails a test. Only the standard library is needed, so composegen can use it through a
build context when it generates a house (like `grid_files.py` in the infdb image).
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

NS = "http://hpxmlonline.com/2019/10"
TEMPLATE = Path(__file__).with_name("rc_cube_template.xml")

M2_TO_FT2 = 10.7639104
M3_TO_FT3 = 35.3146667
# R-values: m2.K/W to h.ft2.F/Btu
RSI_TO_RIMP = 5.678263
W_TO_BTUH = 3.412142

# The heat pump of the cube when none is asked for: a standard three-phase unit of a German
# house (8 to 12 kW). A placeholder until it is sized from the building's peak load.
DEFAULT_HEATING_CAPACITY_W = 10_000.0
M_TO_FT = 3.28084

# Air at 20 C, the value OCHRE uses for the zone capacity.
RHO_AIR = 1.2041  # kg/m3
CP_AIR = 1.005  # kJ/kg.K

# The construction of every face. OCHRE snaps this assembly R-value to the closest
# catalogue row; 0.75 m2.K/W (R 4.3) is the middle of a wide plateau (0.3 to 1.2) that
# maps to one row, so a small change in OCHRE's tables does not move it. A light
# construction needs the least area, hence the least heat capacity, for a given R.
FACE_R_ASM_SI = 0.75
# Measured in OCHRE 0.9.2 for that construction with linear radiation (see
# `dwelling_args`), all six faces together:
# total resistance per m2 of envelope, films included (m2.K/W) ...
FACE_R_TOTAL_SI = 1.099
# ... and the heat the faces and interior mass hold, per m2 of envelope (J/K.m2).
ENVELOPE_J_PER_K_M2 = 25780.0
# Air leakage in ACH at 50 Pa: OCHRE's infiltration model needs a value, so the
# cube gets a very tight one rather than none.
AIR_LEAKAGE_ACH50 = 0.01
# Smallest multiplier worth passing: below it the zone adds nothing and C is all walls.
MIN_MULTIPLIER = 0.05


class RcCubeError(ValueError):
    """The R, C and volume cannot be made into a cube."""


def _q(tag: str) -> str:
    return f"{{{NS}}}{tag}"


def _set_text(parent: ET.Element, path: str, value: float | str) -> None:
    node = parent.find(path)
    if node is None:
        raise RcCubeError(f"Template has no element '{path}'")
    node.text = str(value)


def _qpath(path: str) -> str:
    return "/".join(f"{{{NS}}}{part}" for part in path.split("/"))


def envelope_area_m2(resistance_k_per_w: float) -> float:
    """Area of all six faces together that loses heat at ``1/R`` W/K."""
    return FACE_R_TOTAL_SI / resistance_k_per_w


def zone_capacitance_j_per_k(volume_m3: float, multiplier: float) -> float:
    """What OCHRE gives the indoor zone: air volume times a thermal mass multiplier."""
    return volume_m3 * RHO_AIR * CP_AIR * 1000.0 * multiplier


@dataclass(frozen=True)
class RcCube:
    """What OCHRE needs for the equivalent cube: the HPXML and one Dwelling argument."""

    hpxml: str
    thermal_mass_multiplier: float

    @property
    def dwelling_args(self) -> dict:
        """Extra `Dwelling` arguments; the multiplier is not an HPXML field.

        Radiation is linear: OCHRE's default ("full") also moves heat from the air
        through the interior mass to the cold walls by radiation. That path is not in
        the matrices R and C are measured on: a cube calibrated on the matrices alone
        needed 16 % more heat than R says in a running simulation (4625 W instead of
        4000 W at R = 0.005 K/W, measured 2026-12-02). Linear radiation puts the path
        into the matrices, so what is measured is what runs.
        """
        return {
            "Envelope": {
                "zones": {
                    "Indoor": {"Thermal Mass Multiplier": self.thermal_mass_multiplier}
                },
                "internal_radiation_method": "linear",
                "external_radiation_method": "linear",
            }
        }


def multiplier_for(
    resistance_k_per_w: float, capacitance_j_per_k: float, volume_m3: float
) -> float:
    """The Thermal Mass Multiplier that brings the cube to a capacitance in J/K.

    The faces and interior mass already hold ``ENVELOPE_J_PER_K_M2`` per m2 of
    envelope, and that grows as R shrinks; the indoor zone makes up the rest. A
    capacitance below what the cube holds anyway cannot be reached, and is refused
    rather than rounded up.
    """
    fixed = ENVELOPE_J_PER_K_M2 * envelope_area_m2(resistance_k_per_w)
    multiplier = (capacitance_j_per_k - fixed) / zone_capacitance_j_per_k(
        volume_m3, 1.0
    )
    if multiplier < MIN_MULTIPLIER:
        raise RcCubeError(
            f"A capacitance of {capacitance_j_per_k:.3g} J/K is below what an envelope "
            f"with R={resistance_k_per_w:.3g} K/W holds in its walls anyway "
            f"({fixed:.3g} J/K)."
        )
    return multiplier


def rc_cube(
    resistance_k_per_w: float,
    capacitance_j_per_k: float,
    volume_m3: float,
    *,
    heating_capacity_w: float = DEFAULT_HEATING_CAPACITY_W,
    setpoint_c: float = 20.0,
) -> RcCube:
    """The equivalent cube of one R (K/W), one C (J/K) and a volume (m3)."""
    if resistance_k_per_w <= 0 or capacitance_j_per_k <= 0 or volume_m3 <= 0:
        raise RcCubeError(
            f"R, C and volume must be positive, got R={resistance_k_per_w}, "
            f"C={capacitance_j_per_k}, volume={volume_m3}"
        )
    multiplier = multiplier_for(resistance_k_per_w, capacitance_j_per_k, volume_m3)
    ET.register_namespace("", NS)
    ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
    root = ET.fromstring(TEMPLATE.read_text())
    details = root.find(_qpath("Building/BuildingDetails"))
    assert details is not None

    face_m2 = envelope_area_m2(resistance_k_per_w) / 6
    face_ft2 = face_m2 * M2_TO_FT2
    r_imp = FACE_R_ASM_SI * RSI_TO_RIMP

    construction = details.find(_qpath("BuildingSummary/BuildingConstruction"))
    assert construction is not None
    _set_text(construction, _q("ConditionedFloorArea"), face_ft2)
    _set_text(construction, _q("ConditionedBuildingVolume"), volume_m3 * M3_TO_FT3)

    enclosure = details.find(_q("Enclosure"))
    assert enclosure is not None
    for tag in ("Roof", "Wall", "FrameFloor"):
        for surface in enclosure.iter(_q(tag)):
            _set_text(surface, _q("Area"), face_ft2)
            _set_text(surface, _qpath("Insulation/AssemblyEffectiveRValue"), r_imp)
    measurement = _qpath("AirInfiltration/AirInfiltrationMeasurement")
    _set_text(
        enclosure,
        f"{measurement}/{_q('BuildingAirLeakage')}/{_q('AirLeakage')}",
        AIR_LEAKAGE_ACH50,
    )
    _set_text(
        enclosure,
        f"{measurement}/{_q('InfiltrationHeight')}",
        (volume_m3 / face_m2) * M_TO_FT,
    )

    btuh = heating_capacity_w * W_TO_BTUH
    for tag in ("HeatingCapacity", "CoolingCapacity", "BackupHeatingCapacity"):
        for node in details.iter(_q(tag)):
            node.text = str(btuh)
    for node in details.iter(_q("SetpointTempHeatingSeason")):
        node.text = str(setpoint_c * 9 / 5 + 32)

    return RcCube(ET.tostring(root, encoding="unicode"), multiplier)
