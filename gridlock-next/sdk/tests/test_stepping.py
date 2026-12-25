from datetime import datetime

import pytest
from gridlock_sdk.model import Clock, Context, Model
from gridlock_sdk.spec import InputPort, InstanceSpec, OutputPort
from gridlock_sdk.stepping import Instance, ProtocolError

CLOCK = Clock(datetime(2023, 1, 1), 900.0, 4)


class Doubler(Model):
    def begin_step(self, step, time):
        return {"state": {"step": step}}

    def solve(self, inputs):
        return {"p_w": 2 * inputs["a"]}

    def end_step(self):
        return {"extra": 1}


def make(model=Doubler, wait=True):
    inputs = {"a": InputPort(False, wait, ("x", "y"))}
    outputs = {
        "p_w": OutputPort(False, "k/p_w", 0.1),
        "state": OutputPort(True, "k/state", 0.0),
    }
    context = Context("k", {}, CLOCK)
    return Instance(InstanceSpec("k", context, inputs, outputs), model(context))


def test_waits_for_every_source_then_solves_on_the_sum():
    instance = make()
    assert instance.begin(0) == {"state": {"step": 0}}
    instance.receive("a", "x", 1.0)
    assert instance.solve_if_ready() == {}
    assert instance.starved == ["y"]
    instance.receive("a", "y", 2.0)
    assert instance.solve_if_ready() == {"p_w": 6.0}
    assert instance.solve_if_ready() == {}
    assert instance.end() == {"p_w": 6.0, "extra": 1.0}


def test_small_changes_stay_quiet_but_do_not_accumulate():
    instance = make()
    instance.begin(0)
    instance.receive("a", "x", 1.0)
    instance.receive("a", "y", 1.0)
    assert instance.solve_if_ready() == {"p_w": 4.0}
    instance.receive("a", "y", 1.04)
    assert instance.solve_if_ready() == {}
    instance.receive("a", "y", 1.08)
    assert instance.solve_if_ready() == {"p_w": pytest.approx(4.16)}


def test_new_step_waits_and_publishes_again():
    instance = make()
    for step in range(2):
        instance.begin(step)
        assert instance.starved == ["x", "y"]
        instance.receive("a", "x", 1.0)
        instance.receive("a", "y", 1.0)
        assert instance.solve_if_ready() == {"p_w": 4.0}


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ({"p_w": float("nan")}, "p_w is nan"),
        ({}, "returned no"),
        ({"p_w": 1.0, "typo": 1.0}, "unknown output"),
    ],
)
def test_bad_outputs_fail(output, message):
    class Bad(Doubler):
        def solve(self, inputs):
            return output

    instance = make(Bad, wait=False)
    instance.begin(0)
    with pytest.raises(ProtocolError, match=message):
        instance.solve_if_ready()
