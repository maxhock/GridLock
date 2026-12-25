"""The interface between a simulator and the co-simulation."""

import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

Value = float | dict[str, Any]


@dataclass(frozen=True)
class Clock:
    """The run's time axis: `steps` intervals of `step_s` seconds from `start`."""

    start: datetime
    step_s: float
    steps: int

    def time(self, step: int) -> datetime:
        """Return the start of interval `step`."""
        return self.start + timedelta(seconds=step * self.step_s)

    @property
    def step_h(self) -> float:
        """Return the step length in hours, for power-to-energy conversion."""
        return self.step_s / 3600.0


@dataclass(frozen=True)
class Context:
    """Everything an instance is told about itself.

    `config` holds the validated experiment values in the units of the manifest.
    `forecast_steps` is how many steps a forecast has, the current one included.
    `series` maps a series field to its columns, which have `series_steps` values.
    """

    name: str
    config: Mapping[str, Any]
    clock: Clock
    forecast_steps: int = 0
    series: Mapping[str, Mapping[str, Sequence[float]]] = field(default_factory=dict)
    inputs: frozenset[str] = frozenset()
    outputs: frozenset[str] = frozenset()

    @property
    def series_steps(self) -> int:
        """Return the steps of the run plus those only its last forecast reaches."""
        return self.clock.steps + max(self.forecast_steps - 1, 0)

    @property
    def log(self) -> logging.Logger:
        """Return the logger named after this instance."""
        return logging.getLogger(self.name)


class Model(ABC):
    """One simulated thing: a grid, a home, a battery, a controller.

    A step calls `begin_step` once, `solve` at least once and `end_step` once.
    Only `begin_step` and `end_step` may change state: `solve` is repeated with
    better inputs until the whole system agrees on the step.
    """

    def __init__(self, context: Context) -> None:
        """Keep the context; subclasses build their simulator here."""
        self.context = context

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Start an interval; return outputs that depend on no input of this step."""
        return {}

    @abstractmethod
    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Return the outputs for the current interval given the latest inputs.

        Must return every output port that `begin_step` did not already return.
        An input that nobody has published yet is absent from `inputs`.
        """

    def end_step(self) -> Mapping[str, float]:
        """Commit the interval, using the last `solve`; return extra results."""
        return {}

    def close(self) -> None:  # noqa: B027 - optional, not forgotten
        """Release resources after the last step."""
