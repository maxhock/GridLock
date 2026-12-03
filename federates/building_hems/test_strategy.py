import pytest

from contract import EnvelopeState
from strategy import BandStrategy, battery_request_w


@pytest.mark.parametrize(
    "house_w, expected",
    [
        (1000, -650),  # above the band: discharge the difference
        (350, 0),  # on the target
        (100, 250),  # below: charge the difference
    ],
)
def test_single_target_band(house_w: float, expected: float) -> None:
    assert battery_request_w(house_w, 350, 350) == expected


def test_inside_a_wide_band_the_battery_rests() -> None:
    assert battery_request_w(500, 300, 800) == 0
    assert battery_request_w(900, 300, 800) == -100
    assert battery_request_w(200, 300, 800) == 100


def test_strategy_reads_the_house_load_of_the_envelope() -> None:
    strategy = BandStrategy(350, 350)

    commands = strategy.decide(EnvelopeState(0, 1000, 20), None)

    assert commands.battery_request_w == -650


def test_strategy_does_nothing_before_the_house_is_known() -> None:
    assert BandStrategy(350, 350).decide(None, None).battery_request_w == 0


def test_band_must_not_be_inverted() -> None:
    with pytest.raises(ValueError, match="above max"):
        BandStrategy(500, 300)
