"""A Link carries one value from one role to another, like a HELICS publication.

`delay=0`: a value sent in step t can be read in step t, if the sender went first.
`delay=1`: a value sent in step t is only readable from step t + 1 on, so the reader
always sees the step before. Real HELICS gives equal-period federates one or the
other depending on who runs first; `delay=1` is the case to be careful about.
"""

from typing import Generic, TypeVar

T = TypeVar("T")


class Link(Generic[T]):
    def __init__(self, step_s: float, delay: int = 0):
        self.step_s = step_s
        self.delay = delay
        self._sent: dict[float, T] = {}  # step time -> latest value sent in that step

    def send(self, t: float, value: T) -> None:
        self._sent[t] = value

    def read(self, t: float) -> T | None:
        """The latest value the reader can see at time t, or None if there is none yet."""
        visible = [s for s in self._sent if s <= t - self.delay * self.step_s]
        return self._sent[max(visible)] if visible else None
