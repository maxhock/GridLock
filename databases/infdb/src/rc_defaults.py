"""R and C for a building when only its size is known: the fallback for ro-heat.

InfDB's ro-heat tool is meant to write one R and C per building (`buildings_rc`). Where
that table is missing or unmaintained, a building still has a footprint and a height
from the LOD2 data. This module turns that size into an R and C from a few round
numbers, so a house can still be simulated. It sits in the infdb stage, with the other
reads of InfDB data, and needs only the standard library.

**Every number below is a placeholder, not a measurement.** They are plausible orders of
magnitude for German residential buildings (ISO 13790 for the capacity, a mid-range
U-value for the envelope), chosen so that the whole route runs. They are not TABULA
values, and not from the building's age or type. Replace them, or better the whole
function, with ro-heat's output as soon as that exists for the instance in use.
"""

from dataclasses import dataclass

# PLACEHOLDER: mean U-value of walls, roof and floor together, W/m2.K. Between an
# insulated new building (about 0.3) and an unrefurbished one (about 1.2).
ENVELOPE_U_W_PER_M2K = 0.8
# PLACEHOLDER: air changes per hour through leaks and ventilation.
AIR_CHANGES_PER_HOUR = 0.5
# Heat capacity of air per m3, in Wh/m3.K (a physical constant, not a placeholder).
AIR_WH_PER_M3K = 0.34
# PLACEHOLDER: effective heat capacity per m2 of floor, J/m2.K. ISO 13790 gives 165 kJ
# for a medium-weight building (80 very light, 370 very heavy).
CAPACITY_J_PER_M2K = 165e3
# PLACEHOLDER: ceiling height used to get the floor area from a volume, m.
STOREY_HEIGHT_M = 2.5


@dataclass(frozen=True)
class RcEstimate:
    resistance_k_per_w: float
    capacitance_j_per_k: float
    volume_m3: float


def volume_from_size(footprint_m2: float, height_m: float) -> float:
    """Gross volume of a building from its LOD2 footprint and height, in m3.

    A pitched roof makes the true heated volume smaller than footprint times height,
    so this overestimates a little; no correction is applied because none is known.
    """
    if footprint_m2 <= 0 or height_m <= 0:
        raise ValueError(
            f"Footprint and height must be positive, got {footprint_m2} m2 and {height_m} m"
        )
    return footprint_m2 * height_m


def rc_from_volume(volume_m3: float) -> RcEstimate:
    """A placeholder R (K/W) and C (J/K) for a building of this volume.

    The building is taken as a cube, which fixes its envelope area from the volume.
    Heat loss is the envelope at ``ENVELOPE_U_W_PER_M2K`` plus ventilation; capacity is
    ``CAPACITY_J_PER_M2K`` times the floor area.
    """
    if volume_m3 <= 0:
        raise ValueError(f"Volume must be positive, got {volume_m3} m3")
    envelope_m2 = 6 * volume_m3 ** (2 / 3)
    transmission_w_per_k = ENVELOPE_U_W_PER_M2K * envelope_m2
    ventilation_w_per_k = AIR_WH_PER_M3K * AIR_CHANGES_PER_HOUR * volume_m3
    floor_area_m2 = volume_m3 / STOREY_HEIGHT_M
    return RcEstimate(
        resistance_k_per_w=1 / (transmission_w_per_k + ventilation_w_per_k),
        capacitance_j_per_k=CAPACITY_J_PER_M2K * floor_area_m2,
        volume_m3=volume_m3,
    )
