"""The time axis of a run."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from gridlock.errors import Problems
from gridlock.units import parse_duration

DEFAULT_START = datetime(2023, 1, 1)


@dataclass(frozen=True)
class Clock:
    """`steps` intervals of `step_s` seconds, beginning at `start`."""

    start: datetime
    step_s: float
    steps: int

    def time(self, step: float) -> datetime:
        """Return the start of interval `step`."""
        return self.start + timedelta(seconds=step * self.step_s)

    def rows(self, forecast_steps: int) -> int:
        """Return how many steps a series covers so that the last one sees ahead.

        A forecast begins with the current step, so one of a single step needs
        nothing beyond the run.
        """
        return self.steps + max(forecast_steps - 1, 0)

    def whole_steps(self, seconds: float) -> int:
        """Return how many steps a duration has, refusing a fraction."""
        steps = round(seconds / self.step_s)
        if steps < 1 or abs(steps * self.step_s - seconds) > 1e-6:
            raise ValueError(
                f"{seconds:g} s is not a whole multiple of the step ({self.step_s:g} s)"
            )
        return steps


def read_clock(raw: Mapping[str, Any], problems: Problems) -> Clock | None:
    """Read start, step and exactly one of duration and end."""
    start = _read(raw, "start", _parse_time, problems, DEFAULT_START)
    step = _read(raw, "step", parse_duration, problems)
    end = _read(raw, "end", _parse_time, problems)
    duration = _read(raw, "duration", parse_duration, problems)
    if "step" not in raw:
        problems.add("step", "missing")
    if ("duration" in raw) == ("end" in raw):
        problems.add("duration", "give exactly one of 'duration' and 'end'")
        return None
    if step is not None and step < 1:
        # Rounds take a microsecond of simulated time each and must fit into a step.
        problems.add("step", "must be at least 1 s")
        return None
    if start is None or step is None or (end is None and duration is None):
        return None
    if end is not None:
        duration = (end - start).total_seconds()
        if duration <= 0:
            problems.add("end", f"{end.isoformat()} is not after {start.isoformat()}")
            return None
    clock = Clock(start, step, 1)
    try:
        return Clock(start, step, clock.whole_steps(duration))
    except ValueError as error:
        problems.add("duration" if end is None else "end", error)
        return None


def _read(
    raw: Mapping[str, Any],
    key: str,
    parse: Any,  # noqa: ANN401 - returns what the parser returns
    problems: Problems,
    default: Any = None,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    if key not in raw:
        return default
    try:
        return parse(raw[key])
    except ValueError as error:
        problems.add(key, error)
        return None


def _parse_time(value: object) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    if not isinstance(value, datetime):
        raise ValueError(f"'{value}' is not a time such as 2023-01-15T00:00:00")
    if value.tzinfo is not None:
        raise ValueError(f"'{value.isoformat()}' must not have a UTC offset")
    return value
