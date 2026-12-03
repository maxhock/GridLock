"""One line format for the whole run, so the log reads as the story of each step.

    t=3600   it=1 | hems     | read   | battery.state stamp=0 lag=3600s STALE power=0 W

`t` is the simulation time, `it` the round within the step. A record that carries its
own time is shown with `stamp` (the time it was made for) and `lag` (t minus stamp);
a lag above zero is marked STALE: the reader is working with old data.
"""

from collections.abc import Callable


def lag_text(now: float, stamp: float) -> str:
    lag = now - stamp
    text = f"stamp={stamp:.0f} lag={lag:.0f}s"
    return text + " STALE" if lag > 0 else text


class Trace:
    def __init__(self, out: Callable[[str], None] | None = print):
        self.out = out

    def event(self, t: float, it: int | None, who: str, verb: str, text: str) -> None:
        if self.out is None:
            return
        it_text = "-" if it is None else str(it)
        self.out(f"t={t:<6.0f} it={it_text} | {who:<8} | {verb:<6} | {text}")
