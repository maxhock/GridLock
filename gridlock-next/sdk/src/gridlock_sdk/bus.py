"""HELICS transport: one value federate that exchanges values in lockstep rounds."""

import json
from collections.abc import Iterable
from types import TracebackType

import helics as h

from gridlock_sdk.model import Clock, Value
from gridlock_sdk.network import own_address

ROUND_S = 1e-6


class Bus:
    """A process's connection to the co-simulation."""

    def __init__(
        self, process: str, peers: Iterable[str], broker: tuple[str, int], port: int
    ) -> None:
        """Join the broker; publications and subscriptions follow before `start`.

        The broker connects back to `port`, so it must be reachable from there.
        """
        host, broker_port = broker
        info = h.helicsCreateFederateInfo()
        h.helicsFederateInfoSetCoreTypeFromString(info, "zmq")
        h.helicsFederateInfoSetCoreInitString(
            info,
            f"--federates=1 --broker_address=tcp://{host} --brokerport={broker_port} "
            # Left to itself, HELICS offers the broker an address that only works on
            # one machine, and both sides then wait forever.
            f"--local_interface=tcp://{own_address(host)} --localport={port}",
        )
        # Rounds are the only times at which values are exchanged, so a grant must
        # never come early because somebody else published.
        h.helicsFederateInfoSetFlagOption(info, h.HELICS_FLAG_UNINTERRUPTIBLE, True)
        self._federate = h.helicsCreateValueFederate(process, info)
        self._publications: dict[str, tuple[object, bool]] = {}
        self._subscriptions: dict[str, tuple[object, bool]] = {}
        self._active = h.helicsFederateRegisterGlobalPublication(
            self._federate, _active_key(process), h.HELICS_DATA_TYPE_INT, ""
        )
        self._peer_flags = [
            h.helicsFederateRegisterSubscription(self._federate, _active_key(p), "")
            for p in peers
        ]
        self._sent_active: bool | None = None

    def register_output(self, key: str, is_json: bool) -> None:
        """Offer a value under a global key."""
        kind = h.HELICS_DATA_TYPE_STRING if is_json else h.HELICS_DATA_TYPE_DOUBLE
        handle = h.helicsFederateRegisterGlobalPublication(
            self._federate, key, kind, ""
        )
        self._publications[key] = (handle, is_json)

    def register_input(self, key: str, is_json: bool) -> None:
        """Subscribe to a key; asking twice is fine."""
        if key in self._subscriptions:
            return
        handle = h.helicsFederateRegisterSubscription(self._federate, key, "")
        # A key nobody publishes is a wiring error, not an input that stays empty.
        h.helicsInputSetOption(handle, h.HELICS_HANDLE_OPTION_CONNECTION_REQUIRED, 1)
        self._subscriptions[key] = (handle, is_json)

    def start(self) -> None:
        """Wait until every process has joined."""
        h.helicsFederateEnterExecutingMode(self._federate)

    def publish(self, key: str, value: Value) -> None:
        """Send a value; receivers see it in the next round."""
        handle, is_json = self._publications[key]
        if is_json:
            h.helicsPublicationPublishString(handle, json.dumps(value))
        else:
            h.helicsPublicationPublishDouble(handle, value)

    def set_active(self, active: bool) -> None:
        """Tell the peers whether this process published anything in this round."""
        if active != self._sent_active:
            h.helicsPublicationPublishInteger(self._active, int(active))
            self._sent_active = active

    def peers_active(self) -> bool:
        """Return whether any peer published in the previous round."""
        return any(h.helicsInputGetInteger(flag) for flag in self._peer_flags)

    def updates(self) -> list[tuple[str, Value]]:
        """Return the values that arrived with the last round."""
        new: list[tuple[str, Value]] = []
        for key, (handle, is_json) in self._subscriptions.items():
            if h.helicsInputIsUpdated(handle):
                if is_json:
                    new.append((key, json.loads(h.helicsInputGetString(handle))))
                else:
                    new.append((key, h.helicsInputGetDouble(handle)))
        return new

    def advance(self, clock: Clock, step: int, round_: int = 0) -> None:
        """Move to a round of a step, together with every other process."""
        target = step * clock.step_s + round_ * ROUND_S
        granted = h.helicsFederateRequestTime(self._federate, target)
        if abs(granted - target) > ROUND_S / 10:
            raise RuntimeError(
                f"HELICS granted {granted} s instead of {target} s; "
                "another process has left the run"
            )

    def __enter__(self) -> "Bus":
        """Return the connected bus."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Leave the co-simulation in order, or report the error to it."""
        if exc is not None:
            h.helicsFederateGlobalError(self._federate, 1, str(exc)[:500])
            return
        h.helicsFederateDisconnect(self._federate)
        h.helicsFederateDestroy(self._federate)


def _active_key(process: str) -> str:
    return f"_rounds/{process}/active"
