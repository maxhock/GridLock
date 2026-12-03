"""The HEMS: asks the devices what it needs, settles with them, reports to the grid.

It is the only role that talks to the grid. What to ask the devices is the strategy's
job; this class does the talking, the checking and the summing.
"""

from dataclasses import dataclass
from typing import Protocol, TypeVar

from contract import BatteryState, Commands, EnvelopeState
from strategy import Strategy
from steplog import Trace, lag_text

T_co = TypeVar("T_co", covariant=True)
T_contra = TypeVar("T_contra", contravariant=True)


class Source(Protocol[T_co]):
    """Anything the HEMS can read a value from: a `Link` here, a subscription in a federate."""

    def read(self, t: float) -> T_co | None: ...


class Sink(Protocol[T_contra]):
    """Anything the HEMS can send a value to."""

    def send(self, t: float, value: T_contra) -> None: ...


@dataclass(frozen=True)
class Report:
    """What goes to the grid for one step."""

    time: float
    total_w: float
    house_w: float
    battery_w: float
    settled: bool
    rounds: int


class Hems:
    def __init__(
        self,
        strategy: Strategy,
        envelope_in: Source[EnvelopeState],
        battery_in: Source[BatteryState],
        request_out: Sink[float],
        trace: Trace | None = None,
    ):
        self.strategy = strategy
        self.envelope_in = envelope_in
        self.battery_in = battery_in
        self.request_out = request_out
        self.trace = trace or Trace(None)
        self._reset()

    def _reset(self) -> None:
        self.command: Commands | None = None
        self.settled = False
        self.envelope: EnvelopeState | None = None
        self.battery: BatteryState | None = None

    def start_step(self, t: float) -> None:
        self._reset()

    def turn(self, t: float, it: int) -> None:
        """One round: read the devices, ask the strategy, send the request if it changed."""
        self.envelope = self.envelope_in.read(t)
        self.battery = self.battery_in.read(t)
        self._trace_reads(t, it)

        command = self.strategy.decide(self.envelope, self.battery)
        if command != self.command:
            self.command = command
            self.request_out.send(t, command.battery_request_w)
            self.trace.event(
                t,
                it,
                "hems",
                "send",
                f"battery.request {command.battery_request_w:.0f} W",
            )

        # Settled: the battery has answered this step, and to this very request.
        self.settled = (
            self.battery is not None
            and self.battery.time == t
            and self.battery.requested_w == command.battery_request_w
        )

    def report(self, t: float, rounds: int) -> Report:
        """The grid report, from the latest states, settled or not."""
        house_w = self.envelope.house_load_w if self.envelope else 0.0
        battery_w = self.battery.power_w if self.battery else 0.0
        self._trace_settle(t, rounds)
        report = Report(
            t, house_w + battery_w, house_w, battery_w, self.settled, rounds
        )
        self.trace.event(
            t,
            None,
            "hems",
            "report",
            f"grid {report.total_w:.0f} W = house {house_w:.0f} + battery {battery_w:.0f}",
        )
        return report

    def _trace_reads(self, t: float, it: int) -> None:
        if self.envelope is None:
            self.trace.event(t, it, "hems", "read", "envelope.state none yet")
        else:
            self.trace.event(
                t,
                it,
                "hems",
                "read",
                f"envelope.state {lag_text(t, self.envelope.time)} "
                f"house_load={self.envelope.house_load_w:.0f} W",
            )
        if self.battery is None:
            self.trace.event(t, it, "hems", "read", "battery.state none yet")
        else:
            self.trace.event(
                t,
                it,
                "hems",
                "read",
                f"battery.state {lag_text(t, self.battery.time)} "
                f"requested={self.battery.requested_w:.0f} W "
                f"power={self.battery.power_w:.0f} W soc={self.battery.soc:.2f}",
            )

    def _trace_settle(self, t: float, rounds: int) -> None:
        envelope_lag = t - self.envelope.time if self.envelope else None
        battery_lag = t - self.battery.time if self.battery else None
        self.trace.event(
            t,
            None,
            "hems",
            "settle",
            f"rounds={rounds} "
            f"ack={'OK' if self.settled else 'MISSING'} "
            f"lag envelope={_seconds(envelope_lag)} battery={_seconds(battery_lag)}",
        )


def _seconds(lag: float | None) -> str:
    return "none" if lag is None else f"{lag:.0f}s"
