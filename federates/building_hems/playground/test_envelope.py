from envelope import Envelope

HOUR = 3600


def test_envelope_replays_its_loads_by_step() -> None:
    envelope = Envelope([100.0, 200.0])

    assert envelope.step(0, HOUR).house_load_w == 100.0
    assert envelope.step(HOUR, HOUR).house_load_w == 200.0
    assert envelope.step(2 * HOUR, HOUR).house_load_w == 100.0  # wraps around
    assert envelope.step(HOUR, HOUR).time == HOUR
