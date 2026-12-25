"""Run one process of a co-simulation: many model instances, one HELICS federate."""

import csv
import logging
from collections import defaultdict
from collections.abc import Mapping
from typing import TYPE_CHECKING

from gridlock_sdk.model import Value
from gridlock_sdk.spec import ProcessSpec
from gridlock_sdk.stepping import Instance, ProtocolError

if TYPE_CHECKING:
    from gridlock_sdk.bus import Bus

log = logging.getLogger("gridlock")


def run_process(spec: ProcessSpec, broker_port: int) -> None:
    """Build every instance, take part in every step, stream the results."""
    model_class = spec.model_class()
    # Only now: libhelics brings parts of its own C++ runtime, and extensions loaded
    # after it use them. JAX and HiGHS then crash the interpreter (helics 3.6.1).
    from gridlock_sdk.bus import Bus

    instances = [Instance(i, model_class(i.context)) for i in spec.instances]
    log.info("%s: %d instance(s) of %s", spec.process, len(instances), spec.model)

    listeners: dict[str, list[tuple[Instance, str]]] = defaultdict(list)
    spec.results.parent.mkdir(parents=True, exist_ok=True)
    with (
        spec.results.open("w", newline="", encoding="utf-8") as handle,
        Bus(spec.process, spec.peers, broker_port) as bus,
    ):
        results = csv.writer(handle)
        results.writerow(["step", "instance", "quantity", "value"])
        for instance in instances:
            for output in instance.spec.outputs.values():
                bus.register_output(output.key, output.is_json)
            for port, wiring in instance.spec.inputs.items():
                for source in wiring.sources:
                    bus.register_input(source, wiring.is_json)
                    listeners[source].append((instance, port))
        bus.start()

        for step in range(spec.clock.steps):
            if step:
                bus.advance(spec.clock, step)
            rounds = _run_step(spec, bus, instances, listeners, step)
            for instance in instances:
                for quantity, value in instance.end().items():
                    results.writerow([step, instance.spec.name, quantity, repr(value)])
            handle.flush()
            log.info("step %d/%d: %d rounds", step + 1, spec.clock.steps, rounds)
        for instance in instances:
            instance.model.close()


def _run_step(
    spec: ProcessSpec,
    bus: "Bus",
    instances: list[Instance],
    listeners: Mapping[str, list[tuple[Instance, str]]],
    step: int,
) -> int:
    """Exchange values until a round in which nobody published; return the rounds."""
    pending = [(instance, instance.begin(step)) for instance in instances]
    for round_ in range(1, spec.max_rounds + 1):
        for instance in instances:
            pending.append((instance, instance.solve_if_ready()))
        active = _publish(bus, pending)
        pending = []
        bus.set_active(active)
        bus.advance(spec.clock, step, round_)
        if not active and not bus.peers_active():
            starved = {i.spec.name: i.starved for i in instances if i.starved}
            if starved:
                raise ProtocolError(f"Step {step} settled without inputs: {starved}")
            return round_
        for key, value in bus.updates():
            for instance, port in listeners[key]:
                instance.receive(port, key, value)
    raise ProtocolError(
        f"Step {step} did not settle within {spec.max_rounds} rounds. The coupled "
        "models do not converge: raise max_rounds or loosen the tolerances."
    )


def _publish(bus: "Bus", pending: list[tuple[Instance, dict[str, Value]]]) -> bool:
    # A port may appear twice (begin_step, then solve); only the last value counts.
    latest = {
        instance.spec.outputs[port].key: value
        for instance, outputs in pending
        for port, value in outputs.items()
    }
    for key, value in latest.items():
        bus.publish(key, value)
    return bool(latest)
