"""Drive one model through a step, independent of how values are transported."""

import math
from collections.abc import Mapping

from gridlock_sdk.model import Model, Value
from gridlock_sdk.spec import InstanceSpec


class ProtocolError(RuntimeError):
    """A model or the wiring broke the step protocol."""


class Instance:
    """A model plus the bookkeeping of the step in progress."""

    def __init__(self, spec: InstanceSpec, model: Model) -> None:
        """Pair a model with its ports."""
        self.spec = spec
        self.model = model
        self.values: dict[str, Value] = {}
        self._parts: dict[str, dict[str, float]] = {}
        self._awaited: set[tuple[str, str]] = set()
        self._dirty = True
        self._published: dict[str, Value] = {}

    def begin(self, step: int) -> dict[str, Value]:
        """Open a step; return the outputs to publish right away."""
        self._awaited = {
            (port, source)
            for port, spec in self.spec.inputs.items()
            if spec.wait
            for source in spec.sources
        }
        self._published = {}
        self._dirty = True
        context = self.spec.context
        early = self.model.begin_step(step, context.clock.time(step))
        self._require_known(early)
        return self._changed(early)

    def receive(self, port: str, source: str, value: Value) -> None:
        """Take in one published value."""
        if isinstance(value, dict):
            self.values[port] = value
        else:
            parts = self._parts.setdefault(port, {})
            parts[source] = value
            # In wiring order, so a sum does not depend on arrival order.
            self.values[port] = math.fsum(
                parts[s] for s in self.spec.inputs[port].sources if s in parts
            )
        self._awaited.discard((port, source))
        self._dirty = True

    @property
    def starved(self) -> list[str]:
        """Return the sources this step still waits for."""
        return sorted(source for _, source in self._awaited)

    def solve_if_ready(self) -> dict[str, Value]:
        """Solve when there is something new to solve; return what to publish."""
        if self._awaited or not self._dirty:
            return {}
        self._dirty = False
        outputs = self.model.solve(self.values)
        self._require_known(outputs)
        missing = self.spec.outputs.keys() - outputs.keys() - self._published.keys()
        if missing:
            raise ProtocolError(
                f"{self.spec.name}: solve() returned no {sorted(missing)}"
            )
        return self._changed(outputs)

    def end(self) -> dict[str, float]:
        """Close the step; return every number to record."""
        extra = self.model.end_step()
        for name, value in extra.items():
            self._require_finite(name, value)
        numbers = {k: v for k, v in self._published.items() if not isinstance(v, dict)}
        clash = numbers.keys() & extra.keys()
        if clash:
            raise ProtocolError(f"{self.spec.name}: results clash: {sorted(clash)}")
        return {**numbers, **{name: float(value) for name, value in extra.items()}}

    def _changed(self, outputs: Mapping[str, Value]) -> dict[str, Value]:
        """Keep the outputs that moved beyond their tolerance since last told.

        The first value of a step always counts as moved: receivers wait for it.
        """
        changed: dict[str, Value] = {}
        for port, value in outputs.items():
            previous = self._published.get(port)
            if not isinstance(value, dict):
                value = float(value)
                self._require_finite(port, value)
                tolerance = self.spec.outputs[port].tolerance
                if isinstance(previous, float) and abs(value - previous) <= tolerance:
                    continue
            elif value == previous:
                continue
            changed[port] = value
        self._published.update(changed)
        return changed

    def _require_known(self, outputs: Mapping[str, Value]) -> None:
        unknown = outputs.keys() - self.spec.outputs.keys()
        if unknown:
            raise ProtocolError(
                f"{self.spec.name}: unknown output port(s) {sorted(unknown)}"
            )

    def _require_finite(self, name: str, value: float) -> None:
        if not math.isfinite(value):
            raise ProtocolError(f"{self.spec.name}: {name} is {value}")
