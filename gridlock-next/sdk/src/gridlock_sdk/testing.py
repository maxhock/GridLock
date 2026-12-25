"""Run a model on its own, without HELICS, for unit tests."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from gridlock_sdk.model import Context, Model, Value


@dataclass(frozen=True)
class StepResult:
    """What a model did in one step."""

    early: Mapping[str, Value]
    outputs: Mapping[str, Value]
    recorded: Mapping[str, float]


def simulate(
    model_class: type[Model],
    context: Context,
    inputs: Callable[[int, Mapping[str, Value]], Mapping[str, Value]] = (
        lambda step, early: {}
    ),
) -> list[StepResult]:
    """Drive a model through every step of its clock.

    `inputs(step, early outputs)` supplies the inputs. Each step is solved twice to
    expose a `solve` that changes state, which a real run would repeat unpredictably.
    """
    model = model_class(context)
    results = []
    for step in range(context.clock.steps):
        early = dict(model.begin_step(step, context.clock.time(step)))
        given = inputs(step, early)
        first = dict(model.solve(given))
        outputs = dict(model.solve(given))
        if first != outputs:
            raise AssertionError(
                f"solve() is not repeatable in step {step}: {first} != {outputs}"
            )
        results.append(StepResult(early, outputs, dict(model.end_step())))
    model.close()
    return results
