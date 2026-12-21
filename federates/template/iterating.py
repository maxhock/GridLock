"""A CST federate that settles a same-step exchange with another federate by iterating.

CST's time loop asks HELICS for the next time and gets one answer. That cannot close a
loop between two federates inside one step: whoever runs first reads the other's value
from the step before. This subclass asks for the next time *iteratively*. HELICS then
grants the same time again while any federate has published something new at it, and
only moves on once the exchange has stopped changing.

A federate built on it provides two things:

- `begin_step()`, run once when a new time is granted: advance the model, commit what
  the last iteration of the previous step settled on.
- `update_internal_model()`, run on every iteration, including the first: read the
  inputs, publish. It has to be a function of the inputs and the state `begin_step`
  left, so running it again with the other side's new value gives the settled answer.

Publications go out on every iteration, but are logged once, with the values of the
last iteration, so the results database holds one row per federate and time. The last
time iterates too: CST's loop would end after its first round, so `run_cosim_loop`
adds the remaining rounds (`_finish_last_step`).

What counts as "changed" is HELICS's own rule: composegen writes `only_transmit_on_change`
and a tolerance (from the federate's `interface.yaml`, in the unit of the publisher) into
each publication's HELICS config. A value that moved less than that is not sent, so a
request the other side has already answered is not sent again and the iteration ends
by itself. The first request of a step is forced to iterate once
(`HELICS_ITERATION_REQUEST_FORCE_ITERATION`): otherwise a partner that stayed silent in
round 0 (its value did not change) lets this federate move on before the answer of
round 1 arrives.

With `iterate = False` the same loop runs on plain HELICS time requests: one round per
step, and a value another federate publishes at the same time arrives one step late.

This file lives in `federates/template/`, the starting point for a new federate. A
federate that iterates copies it next to its `main.py` and subclasses `IteratingFederate`.
"""

from __future__ import annotations

import helics as h
from cosim_toolbox.sims import Federate

# More rounds than this in one step means the exchange does not settle: two values that
# keep changing each other. A federate and its partner usually need 3 or 4 rounds, so this is
# far above any normal run, and a run that reaches it stops with an error instead of hanging.
MAX_ROUNDS_PER_STEP = 25


class IteratingFederate(Federate):
    """A `Federate` whose time steps iterate until the federation stops changing."""

    def __init__(self, federate_name: str):
        """Bind to a federate name; HELICS objects are made in `create_federate`."""
        super().__init__(federate_name)
        # Inputs that have received a value at least once. An input that never did reads
        # as a default, which must not pass for something another federate said.
        self._seen: set[str] = set()
        # False: plain HELICS time requests, one round per step (see the module doc).
        self.iterate = True
        # What went out in the current step, and the time it is not yet logged for.
        self._sent: dict[str, object] = {}
        self._unlogged_time: float | None = None
        self._rounds_this_step = 0

    def find_key(self, keys: object, suffix: str) -> str:
        """The one registered key ending in `suffix`.

        Keys are discovered from the CST federation config rather than built, since
        composegen derives the HELICS key names from the experiment tree.
        """
        matches = [k for k in keys if k == suffix or k.endswith(f"/{suffix}")]  # type: ignore[attr-defined]
        if len(matches) != 1:
            raise ValueError(
                f"'{self.federate_name}' needs exactly one key ending in '{suffix}', "
                f"found {matches} among {list(keys)}"  # type: ignore[call-overload]
            )
        return matches[0]

    def has_seen(self, key: str) -> bool:
        """Whether the input `key` has received a value yet."""
        return key in self._seen

    def get_data_from_federation(self) -> None:
        """CST's read of the inputs, after noting which ones have news."""
        for index in range(self.hfed.n_inputs):
            subscription = self.hfed.get_subscription_by_index(index)
            if subscription.is_updated():
                name = subscription.name
                self._seen.add(
                    subscription.target if name.startswith("_input_") else name
                )
        super().get_data_from_federation()

    def begin_step(self) -> None:
        """Called once per granted time, before the first `update_internal_model`."""

    def end_step(self) -> None:
        """Called when HELICS has granted the next step. Nobody has anything new to say
        about the step that just ended, so its last round is the settled one. It runs
        before that step is logged, so a federate can still complete its record."""

    def enter_executing_mode(self) -> None:
        """Enter executing mode, which grants time 0 and starts that step."""
        super().enter_executing_mode()
        self.begin_step()

    def on_enter_executing_mode(self) -> None:
        """Publish the first iteration of t=0, before the first time step."""
        self.update_internal_model()
        self._publish()

    def run_cosim_loop(self) -> None:
        """CST's loop, then the rounds of the last step that its loop would skip.

        This relies on CST's loop ending with `granted_time == stop_time`, and on
        `destroy_federate` (which logs the last step) running afterwards.
        """
        super().run_cosim_loop()
        if self.iterate:
            self._finish_last_step()

    def _finish_last_step(self) -> None:
        """Keep iterating at the last time until the exchange has stopped changing.

        CST's loop is `while granted_time < stop_time`: the grant of the last time
        ends it after one round, so that step would hold the other side's values from
        the step before (the HEMS reported `settled: false` at the end of every run).
        The request is for a time past the end. HELICS answers it with the current
        time again as long as a federate that iterates has published something new,
        and with the next step once nobody has, which is not used and not logged:
        `granted_time` stays at the last time, so `destroy_federate` logs that step once.
        """
        while self._request_next_time()[1] != h.HELICS_ITERATION_RESULT_NEXT_STEP:
            self._another_round()
        self.end_step()

    def _another_round(self) -> None:
        """Another iteration of the current time: read what changed, answer.

        Raises when a step needs more than `MAX_ROUNDS_PER_STEP`: this container then
        exits with an error, which stops the whole run (`--abort-on-container-failure`).
        """
        self._rounds_this_step += 1
        if self._rounds_this_step > MAX_ROUNDS_PER_STEP:
            raise RuntimeError(
                f"'{self.federate_name}' is still iterating at t={self.granted_time:.0f} s "
                f"after {MAX_ROUNDS_PER_STEP} rounds: the exchange with the other "
                f"federates does not settle."
            )
        self.get_data_from_federation()
        self.update_internal_model()
        self._publish()

    def simulate_next_step(self) -> None:
        """Ask for the next time; a grant of the current one means iterate again."""
        status_time, status = self._request_next_time()
        if status != h.HELICS_ITERATION_RESULT_NEXT_STEP:
            self._another_round()
            return
        self.end_step()
        self.log_publications()
        self.granted_time = status_time
        self._rounds_this_step = 0
        self.get_data_from_federation()
        self.begin_step()
        self.update_internal_model()
        self._publish()

    def _request_next_time(self) -> tuple[float, int]:
        """The granted time and whether it is a new step or another round of this one."""
        next_time = self.granted_time + self.period
        if not self.iterate:
            return (
                self.hfed.request_time(next_time),
                h.HELICS_ITERATION_RESULT_NEXT_STEP,
            )
        # The first request of a step forces a round, see the module doc.
        first = self._rounds_this_step == 0
        return self.hfed.request_time_iterative(
            next_time,
            (
                h.HELICS_ITERATION_REQUEST_FORCE_ITERATION
                if first
                else h.HELICS_ITERATION_REQUEST_ITERATE_IF_NEEDED
            ),
        )

    def _publish(self) -> None:
        """Send the queued values to HELICS without logging them yet."""
        publications = self.data_to_federation["publications"]
        for key, value in publications.items():
            if value is None:
                continue
            self.hfed.get_publication_by_name(key).publish(value)
            self._sent[key] = value
        self._unlogged_time = self.granted_time

    def log_publications(self) -> None:
        """Log the values last published, at the time they were published for."""
        if self._unlogged_time is None:
            return
        for key, value in self._sent.items():
            tags = self.pubs[key].get("tags", {})
            if tags.get("logger", "maybe") == "yes" or (
                tags.get("logger", "maybe") == "maybe" and self.fed_collect != "no"
            ):
                self.write_to_logger(
                    self.federate_name,
                    key,
                    value,
                    table=f"hdt_{self.pubs[key]['type'].lower()}",
                    message_time=self._unlogged_time,
                )
        self._unlogged_time = None

    def destroy_federate(self) -> None:
        """Log the last step, which no later grant would have logged, then leave."""
        self.log_publications()
        super().destroy_federate()
