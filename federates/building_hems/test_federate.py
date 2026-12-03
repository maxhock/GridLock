"""The HEMS federate without a HELICS federation: keys, settings and one round of talk.

Needs cosim-toolbox and helics, so it runs in the image's `test` stage and is skipped
on a bare host.
"""

import json
from unittest.mock import MagicMock

import pytest

pytest.importorskip("cosim_toolbox")

import helics as h  # noqa: E402
from cosim_toolbox.sims import Federate  # noqa: E402
from contract import BatteryState, EnvelopeState, to_json  # noqa: E402
from iterating import MAX_ROUNDS_PER_STEP  # noqa: E402
from main import HemsFederate, report_record, settings_from_document  # noqa: E402
from adapters import HelicsIn, HelicsOut  # noqa: E402
from hems import Hems, Report  # noqa: E402
from strategy import BandStrategy  # noqa: E402

ENVELOPE_KEY = "g/hems_6/envelope_state"
BATTERY_KEY = "g/battery_6/state"
REQUEST_KEY = "g/hems_6/request"
LOAD_KEY = "g/load_6/active_power"
REACTIVE_KEY = "g/load_6/reactive_power"
STATE_KEY = "g/hems_6/state"


def _federate(iterate: bool = True) -> HemsFederate:
    """A HEMS wired to plain dicts instead of HELICS, band 350..350 W."""
    federate = HemsFederate("g.hems_6")
    federate.period = 3600
    federate.iterate = iterate
    federate.granted_time = 0
    federate.data_from_federation = {"inputs": {ENVELOPE_KEY: None, BATTERY_KEY: None}}
    federate.data_to_federation = {
        "publications": {
            LOAD_KEY: None,
            REACTIVE_KEY: None,
            REQUEST_KEY: None,
            STATE_KEY: None,
        }
    }
    federate.load_key, federate.reactive_power_key = LOAD_KEY, REACTIVE_KEY
    federate.state_key = STATE_KEY
    federate.hems = Hems(
        BandStrategy(350, 350),
        HelicsIn(federate._inputs, ENVELOPE_KEY, EnvelopeState),
        HelicsIn(federate._inputs, BATTERY_KEY, BatteryState),
        HelicsOut(federate._publications, REQUEST_KEY),
    )
    return federate


def test_settings_need_a_strategy_and_a_real_bool() -> None:
    settings = settings_from_document("h", {"strategy": {"name": "band"}})
    assert settings.iterate is True

    with pytest.raises(ValueError, match="strategy"):
        settings_from_document("h", {})
    with pytest.raises(ValueError, match="iterate"):
        settings_from_document("h", {"strategy": {"name": "band"}, "iterate": "no"})


def test_find_key_takes_exactly_one_match() -> None:
    federate = HemsFederate("g.hems_6")
    keys = {LOAD_KEY: 0, REACTIVE_KEY: 0}

    assert federate.find_key(keys, "active_power") == LOAD_KEY
    with pytest.raises(ValueError, match="exactly one"):
        federate.find_key(keys, "request")
    with pytest.raises(ValueError, match="exactly one"):
        federate.find_key(keys, "power")  # the suffix must start after a '/'


def test_a_round_asks_the_battery_and_tells_the_grid_the_sum() -> None:
    federate = _federate()
    inputs = federate.data_from_federation["inputs"]
    publications = federate.data_to_federation["publications"]
    federate.begin_step()

    inputs[ENVELOPE_KEY] = to_json(EnvelopeState(0.0, 1000.0, 20.0, 80.0))
    federate.update_internal_model()
    # Round 0: no battery answer yet. It asks for -650 W and reports the house alone.
    assert publications[REQUEST_KEY] == -650.0
    assert publications[LOAD_KEY] == 1000.0
    assert publications[REACTIVE_KEY] == 80.0

    inputs[BATTERY_KEY] = to_json(BatteryState(0.0, -650.0, -650.0, 0.4, 900, 800))
    publications[REQUEST_KEY] = None  # what `publish_once` does after sending
    federate.update_internal_model()
    # Round 1: the battery answered this step to this request. Settled, no new request.
    assert publications[LOAD_KEY] == pytest.approx(350.0)
    assert publications[REQUEST_KEY] is None
    record = json.loads(publications[STATE_KEY])
    assert record["hems"] == {"settled": True, "rounds": 2, "mode": "iterate"}
    assert record["loads_w"] == {
        "house": 1000.0,
        "battery": -650.0,
        "grid_total": 350.0,
    }


def test_a_stale_battery_answer_is_not_settled() -> None:
    federate = _federate(iterate=False)
    federate.granted_time = 3600
    inputs = federate.data_from_federation["inputs"]
    federate.begin_step()
    inputs[ENVELOPE_KEY] = to_json(EnvelopeState(3600.0, 1000.0, 20.0))
    inputs[BATTERY_KEY] = to_json(BatteryState(0.0, 0.0, 0.0, 0.5, 900, 800))

    federate.update_internal_model()

    assert federate.hems is not None and federate.hems.settled is False
    record = json.loads(federate.data_to_federation["publications"][STATE_KEY])
    assert record["hems"]["mode"] == "lag"


def test_report_record_has_the_house_federate_envelope() -> None:
    report = Report(3600.0, 350.0, 1000.0, -650.0, True, 2)
    record = report_record(report, "hems_6", 3600, 80.0, None, None, True)

    assert record["grid_exchange"]["total_load_w"] == 350.0
    assert record["battery"]["soc"] is None


LAST_TIME = 86400
PAST_THE_END = LAST_TIME + 3600  # what the extra rounds ask HELICS for
AGAIN = h.HELICS_ITERATION_RESULT_ITERATING
DONE = h.HELICS_ITERATION_RESULT_NEXT_STEP


class _FakeHelicsFederate:
    """Answers iterative time requests from a list, and notes the times asked for."""

    def __init__(self, answers: list[int]):
        self.answers = list(answers)
        self.requests: list[float] = []

    def request_time_iterative(
        self, time: float, _iteration_request: int
    ) -> tuple[float, int]:
        self.requests.append(time)
        return time, self.answers.pop(0)


def _at_the_last_step(
    monkeypatch: pytest.MonkeyPatch, answers: list[int]
) -> tuple[HemsFederate, _FakeHelicsFederate, MagicMock, MagicMock]:
    """A federate granted the last time, answered by `answers`, with its model mocked."""
    federate = _federate()
    federate.granted_time = LAST_TIME
    fake = _FakeHelicsFederate(answers)
    read_inputs, update_model = MagicMock(), MagicMock()
    monkeypatch.setattr(federate, "hfed", fake)
    monkeypatch.setattr(federate, "get_data_from_federation", read_inputs)
    monkeypatch.setattr(federate, "update_internal_model", update_model)
    return federate, fake, read_inputs, update_model


def test_the_last_step_keeps_iterating_until_nobody_asks_for_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate, fake, read_inputs, update_model = _at_the_last_step(
        monkeypatch, [AGAIN, AGAIN, DONE]
    )

    federate._finish_last_step()

    assert fake.requests == [PAST_THE_END] * 3
    assert read_inputs.call_count == update_model.call_count == 2  # a round per AGAIN


def test_the_last_step_is_still_logged_once_at_the_last_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate, _, _, _ = _at_the_last_step(monkeypatch, [AGAIN, AGAIN, DONE])

    federate._finish_last_step()

    # the rounds publish for the last time, and the one grant past the end is dropped
    assert federate._unlogged_time == LAST_TIME
    assert federate.granted_time == LAST_TIME


def test_the_last_step_needs_no_extra_round_when_it_is_already_settled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate, fake, _, update_model = _at_the_last_step(monkeypatch, [DONE])

    federate._finish_last_step()

    update_model.assert_not_called()
    assert len(fake.requests) == 1


@pytest.mark.parametrize("iterate, runs_last_rounds", [(True, True), (False, False)])
def test_only_an_iterating_federate_adds_rounds_after_csts_loop(
    monkeypatch: pytest.MonkeyPatch, iterate: bool, runs_last_rounds: bool
) -> None:
    federate = _federate(iterate=iterate)
    cst_loop, last_rounds = MagicMock(), MagicMock()
    monkeypatch.setattr(Federate, "run_cosim_loop", cst_loop)
    monkeypatch.setattr(federate, "_finish_last_step", last_rounds)

    federate.run_cosim_loop()

    cst_loop.assert_called_once()
    assert last_rounds.called is runs_last_rounds


def test_a_step_that_never_settles_stops_with_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    always_again = [AGAIN] * (MAX_ROUNDS_PER_STEP + 5)
    federate, fake, _, update_model = _at_the_last_step(monkeypatch, always_again)

    with pytest.raises(RuntimeError, match="does not settle"):
        federate._finish_last_step()

    assert update_model.call_count == MAX_ROUNDS_PER_STEP  # the next round is the error


def test_the_round_count_starts_again_with_every_new_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate, _, _, _ = _at_the_last_step(monkeypatch, [DONE])
    federate._rounds_this_step = MAX_ROUNDS_PER_STEP  # a step that just made it
    for name in ("log_publications", "begin_step"):
        monkeypatch.setattr(federate, name, MagicMock())

    federate.simulate_next_step()  # DONE: a new step is granted

    assert federate._rounds_this_step == 0
