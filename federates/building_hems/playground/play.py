"""Play with the HEMS: one day, a made-up house, a battery, a band strategy.

    python play.py                  # iterate: HEMS and battery settle inside each step
    python play.py --mode lag       # one round per step, every link one step behind
    python play.py --target 500 --quiet

Read the trace top to bottom: each step shows who read what, how old it was (lag) and
what the grid finally got. Try `--mode lag` and compare the `settle` and `report` lines.
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

# The HEMS federate lives one directory up; in the image's test stage everything is flat.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from contract import BatteryState, EnvelopeState  # noqa: E402
from devices import Battery  # noqa: E402
from envelope import Envelope  # noqa: E402
from hems import Hems, Report  # noqa: E402
from link import Link  # noqa: E402
from strategy import BandStrategy, Strategy  # noqa: E402
from steplog import Trace  # noqa: E402

STEP_S = 3600
MAX_ROUNDS = 5

# A made-up day in W: night base load, a morning peak, a long evening peak.
DAY_W = [300.0] * 6 + [
    1500, 1800, 900, 400, 400, 800, 600, 400, 400, 500, 1500, 2500, 2800, 2600, 1200,
    600, 400, 300,
]  # fmt: skip


@dataclass(frozen=True)
class Row:
    report: Report
    soc: float


def run(
    strategy: Strategy,
    mode: str = "iterate",
    steps: int = 24,
    trace: Trace | None = None,
    loads_w: list[float] = DAY_W,
) -> list[Row]:
    """Run `steps` steps. `iterate`: links are same-step and the HEMS may take several
    rounds per step. `lag`: every link is one step behind and there is one round."""
    trace = trace or Trace(None)
    delay, rounds = (0, MAX_ROUNDS) if mode == "iterate" else (1, 1)
    envelope_link: Link[EnvelopeState] = Link(STEP_S, delay)
    battery_link: Link[BatteryState] = Link(STEP_S, delay)
    request_link: Link[float] = Link(STEP_S, delay)

    envelope = Envelope(loads_w)
    battery = Battery(capacity_kwh=2, max_power_w=1000, step_s=STEP_S)
    hems = Hems(strategy, envelope_link, battery_link, request_link, trace)

    rows = []
    for step in range(steps):
        t = step * STEP_S
        if step > 0:
            battery.commit()
        hems.start_step(t)

        state = envelope.step(t, STEP_S)
        envelope_link.send(t, state)
        trace.event(t, 0, "envelope", "step", f"house load {state.house_load_w:.0f} W")

        answered_request = None
        soc = battery.soc
        for it in range(rounds):
            hems.turn(t, it)
            request = request_link.read(t)
            if request is not None and request != answered_request:
                trace.event(t, it, "battery", "read", f"hems.request {request:.0f} W")
                answer = battery.answer(t, request)
                battery_link.send(t, answer)
                answered_request = request
                soc = answer.soc
                trace.event(
                    t,
                    it,
                    "battery",
                    "answer",
                    f"power {answer.power_w:.0f} W soc {answer.soc:.2f} "
                    f"(request {request:.0f} W)",
                )
            if hems.settled:
                break

        rows.append(Row(hems.report(t, it + 1), soc))
    return rows


def print_summary(rows: list[Row], strategy: BandStrategy) -> None:
    print(f"\nband {strategy.min_w:.0f}..{strategy.max_w:.0f} W at the meter")
    print(
        f"{'t':>6} {'house':>7} {'battery':>8} {'grid':>7} {'settled':>8} {'rounds':>7} {'soc':>5}"
    )
    for row in rows:
        r = row.report
        print(
            f"{r.time:>6.0f} {r.house_w:>7.0f} {r.battery_w:>8.0f} {r.total_w:>7.0f} "
            f"{'yes' if r.settled else 'no':>8} {r.rounds:>7} {row.soc:>5.2f}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--mode", choices=["iterate", "lag"], default="iterate")
    parser.add_argument("--target", type=float, default=350.0, help="meter power in W")
    parser.add_argument("--steps", type=int, default=24)
    parser.add_argument("--quiet", action="store_true", help="summary only, no trace")
    args = parser.parse_args()

    strategy = BandStrategy(args.target, args.target)
    trace = Trace(None if args.quiet else print)
    rows = run(strategy, args.mode, args.steps, trace)
    print_summary(rows, strategy)


if __name__ == "__main__":
    main()
