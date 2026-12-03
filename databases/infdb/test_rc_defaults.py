import pytest

from src import rc_defaults
from src.rc_defaults import rc_from_volume, volume_from_size


def test_volume_is_footprint_times_height() -> None:
    assert volume_from_size(100, 7.5) == 750


@pytest.mark.parametrize("args", [(0, 5), (100, 0), (-1, 5)])
def test_a_building_without_size_is_refused(args: tuple[float, float]) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        volume_from_size(*args)


def test_the_estimate_follows_the_stated_formula() -> None:
    estimate = rc_from_volume(400.0)
    loss = (
        rc_defaults.ENVELOPE_U_W_PER_M2K * 6 * 400.0 ** (2 / 3)
        + rc_defaults.AIR_WH_PER_M3K * rc_defaults.AIR_CHANGES_PER_HOUR * 400.0
    )

    assert estimate.resistance_k_per_w == pytest.approx(1 / loss)
    assert estimate.capacitance_j_per_k == pytest.approx(
        rc_defaults.CAPACITY_J_PER_M2K * 400.0 / rc_defaults.STOREY_HEIGHT_M
    )


def test_a_bigger_building_loses_more_heat_and_holds_more() -> None:
    small, large = rc_from_volume(300.0), rc_from_volume(900.0)

    assert large.resistance_k_per_w < small.resistance_k_per_w
    assert large.capacitance_j_per_k > small.capacitance_j_per_k


def test_a_nonpositive_volume_is_refused() -> None:
    with pytest.raises(ValueError, match="must be positive"):
        rc_from_volume(0)
