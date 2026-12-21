"""The iterating base class without a HELICS federation: rounds, last step, round cap.

Runs in the image's `test` stage. HELICS is replaced by a fake that answers iterative
time requests from a list.
"""

from unittest.mock import MagicMock

import helics as h
import pytest
from cosim_toolbox.sims import Federate

from iterating import MAX_ROUNDS_PER_STEP, IteratingFederate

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


def _federate(iterate: bool = True) -> IteratingFederate:
    federate = IteratingFederate("g.iterating_0")
    federate.period = 3600
    federate.iterate = iterate
    federate.granted_time = LAST_TIME
    return federate


def _with_answers(
    monkeypatch: pytest.MonkeyPatch, federate: IteratingFederate, answers: list[int]
) -> tuple[_FakeHelicsFederate, MagicMock, MagicMock]:
    """Fake HELICS and a mocked model, so only the loop is under test."""
    fake = _FakeHelicsFederate(answers)
    read_inputs, update_model = MagicMock(), MagicMock()
    monkeypatch.setattr(federate, "hfed", fake)
    monkeypatch.setattr(federate, "get_data_from_federation", read_inputs)
    monkeypatch.setattr(federate, "update_internal_model", update_model)
    monkeypatch.setattr(federate, "_publish", MagicMock())
    return fake, read_inputs, update_model


def test_the_last_step_keeps_iterating_until_nobody_asks_for_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate = _federate()
    fake, read_inputs, update_model = _with_answers(
        monkeypatch, federate, [AGAIN, AGAIN, DONE]
    )

    federate._finish_last_step()

    assert fake.requests == [PAST_THE_END] * 3
    assert read_inputs.call_count == update_model.call_count == 2  # a round per AGAIN


def test_the_last_step_needs_no_extra_round_when_it_is_already_settled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate = _federate()
    fake, _, update_model = _with_answers(monkeypatch, federate, [DONE])

    federate._finish_last_step()

    update_model.assert_not_called()
    assert len(fake.requests) == 1


def test_the_grant_past_the_end_is_dropped_and_the_last_step_logged_at_its_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate = _federate()
    federate._unlogged_time = LAST_TIME
    _with_answers(monkeypatch, federate, [AGAIN, DONE])

    federate._finish_last_step()

    assert federate.granted_time == LAST_TIME


@pytest.mark.parametrize("iterate, adds_rounds", [(True, True), (False, False)])
def test_only_an_iterating_federate_adds_rounds_after_csts_loop(
    monkeypatch: pytest.MonkeyPatch, iterate: bool, adds_rounds: bool
) -> None:
    federate = _federate(iterate=iterate)
    cst_loop, last_rounds = MagicMock(), MagicMock()
    monkeypatch.setattr(Federate, "run_cosim_loop", cst_loop)
    monkeypatch.setattr(federate, "_finish_last_step", last_rounds)

    federate.run_cosim_loop()

    cst_loop.assert_called_once()
    assert last_rounds.called is adds_rounds


def test_a_grant_of_the_same_time_is_another_round_and_a_new_time_a_new_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate = _federate()
    federate.granted_time = 0
    fake, _, update_model = _with_answers(monkeypatch, federate, [AGAIN, DONE])
    begin = MagicMock()
    monkeypatch.setattr(federate, "begin_step", begin)

    federate.simulate_next_step()  # HELICS grants the same time again

    assert federate.granted_time == 0
    assert federate._rounds_this_step == 1
    begin.assert_not_called()

    federate.simulate_next_step()  # HELICS moves on

    assert federate.granted_time == 3600
    assert federate._rounds_this_step == 0
    begin.assert_called_once()
    assert update_model.call_count == 2  # the extra round and the new step


def test_a_step_that_never_settles_stops_with_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    federate = _federate()
    federate.granted_time = 0
    _with_answers(monkeypatch, federate, [AGAIN] * (MAX_ROUNDS_PER_STEP + 1))

    with pytest.raises(RuntimeError, match="does not settle"):
        for _ in range(MAX_ROUNDS_PER_STEP + 1):
            federate.simulate_next_step()


def test_without_iteration_a_time_request_is_a_plain_helics_request() -> None:
    federate = _federate(iterate=False)
    hfed = MagicMock()
    hfed.request_time.return_value = LAST_TIME + 3600
    federate.hfed = hfed

    granted, status = federate._request_next_time()

    assert (granted, status) == (LAST_TIME + 3600, DONE)
    hfed.request_time_iterative.assert_not_called()


def test_find_key_names_the_registered_keys_when_there_is_no_single_match() -> None:
    federate = _federate()

    assert federate.find_key(["g/a/x", "g/b/y"], "x") == "g/a/x"
    with pytest.raises(ValueError, match="g/a/x"):
        federate.find_key(["g/a/x", "g/b/x"], "x")
