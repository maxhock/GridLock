"""The device contract as JSON, and the adapters that carry it through HELICS."""

import pytest

from adapters import HelicsIn, HelicsOut
from contract import BatteryState, EnvelopeState, from_json, to_json
from strategy import BandStrategy, make_strategy


def test_states_survive_json() -> None:
    envelope = EnvelopeState(3600.0, 450.0, 20.5, 12.0)
    battery = BatteryState(3600.0, -100.0, -100.0, 0.4, 900.0, 800.0)

    assert from_json(EnvelopeState, to_json(envelope)) == envelope
    assert from_json(BatteryState, to_json(battery)) == battery


def test_an_unknown_field_raises_instead_of_being_dropped() -> None:
    with pytest.raises(TypeError):
        from_json(
            EnvelopeState, '{"time": 0, "house_load_w": 1, "indoor_c": 2, "x": 3}'
        )


def test_helics_in_reads_the_latest_state_or_none() -> None:
    inputs: dict = {"a/state": None}
    link = HelicsIn(lambda: inputs, "a/state", EnvelopeState)
    assert link.read(0) is None

    inputs["a/state"] = to_json(EnvelopeState(0.0, 300.0, 20.0))
    assert link.read(0) == EnvelopeState(0.0, 300.0, 20.0)


def test_helics_out_queues_the_number_on_its_key() -> None:
    publications: dict = {"b/request": None}
    HelicsOut(lambda: publications, "b/request").send(0, -250.0)
    assert publications["b/request"] == -250.0


def test_make_strategy_builds_the_named_one_and_refuses_others() -> None:
    strategy = make_strategy({"name": "band", "min_w": 350, "max_w": 350})
    assert isinstance(strategy, BandStrategy) and strategy.max_w == 350

    with pytest.raises(ValueError, match="Unknown HEMS strategy"):
        make_strategy({"name": "mpc"})
    with pytest.raises(TypeError):
        make_strategy({"name": "band", "target": 350})


@pytest.mark.parametrize("unset", [None, "", "0.0", "-1e+49", "[]"])
def test_helics_in_treats_an_unpublished_input_as_nothing_yet(unset: object) -> None:
    link = HelicsIn(lambda: {"a/state": unset}, "a/state", EnvelopeState)

    assert link.read(0) is None
