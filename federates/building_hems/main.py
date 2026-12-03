"""HEMS federate entry point: the building's energy manager, on the grid side.

It talks to the building's devices (the OCHRE house as the thermal envelope, a battery),
settles final values with them inside each step, and tells the grid one power: the sum.
It is the only federate of the building that publishes to the grid. What it asks the
devices is the strategy's job (`strategy.py`), named in the experiment.

Usage:
    python main.py --scenario TestGrid_20260804_120000 --federate_name building-hems_6
"""

import argparse
import json
import logging
import os
from dataclasses import dataclass
from typing import Any

from adapters import HelicsIn, HelicsOut
from contract import BatteryState, EnvelopeState
from hems import Hems, Report
from iterating import IteratingFederate
from steplog import Trace
from strategy import make_strategy

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HemsSettings:
    """What the experiment says about this HEMS, as composegen stored it."""

    strategy: dict[str, Any]
    iterate: bool


def settings_from_document(
    federate_name: str, document: dict[str, Any]
) -> HemsSettings:
    """Read the stored settings. Raises on a missing strategy or a non-bool `iterate`."""
    strategy = document.get("strategy")
    if not isinstance(strategy, dict) or not strategy:
        raise ValueError(
            f"No 'strategy' in the metadata store for '{federate_name}'. Ensure "
            f"composegen ran with a strategy set on this HEMS."
        )
    iterate = document.get("iterate", True)
    if not isinstance(iterate, bool):
        raise ValueError(f"'iterate' for '{federate_name}' must be true or false.")
    return HemsSettings(strategy, iterate)


def report_record(
    report: Report,
    federate_name: str,
    dt_seconds: int,
    reactive_var: float,
    battery: BatteryState | None,
    envelope: EnvelopeState | None,
    iterate: bool,
) -> dict[str, Any]:
    """The `state` record: what the grid was told, and what it is made of.

    The same envelope as the house federates' records (`grid_exchange`, `loads_w`), so
    a dashboard reads it the same way. `hems` says how the step went: `settled` is
    whether the battery answered this very step to the final request, `rounds` how
    many iterations it took.
    """
    return {
        "schema_version": 1,
        "federate": federate_name,
        "time": report.time,
        "dt_s": dt_seconds,
        "grid_exchange": {
            "total_load_w": report.total_w,
            "reactive_power_var": reactive_var,
            "sign_convention": "positive_consumption",
        },
        "loads_w": {
            "house": report.house_w,
            "battery": report.battery_w,
            "grid_total": report.total_w,
        },
        "battery": {
            "power_w": report.battery_w,
            "soc": battery.soc if battery else None,
            "requested_w": battery.requested_w if battery else None,
        },
        "state": {"t_indoor_c": envelope.indoor_c if envelope else None},
        "hems": {
            "settled": report.settled,
            "rounds": report.rounds,
            "mode": "iterate" if iterate else "lag",
        },
    }


class HemsFederate(IteratingFederate):
    """HEMS federate using CST for lifecycle/time management."""

    def __init__(self, federate_name: str):
        """Bind to a federate name; the HEMS is built in `create_federate`."""
        super().__init__(federate_name)
        self.hems: Hems | None = None
        self.iteration = 0
        self.load_key = ""
        self.reactive_power_key = ""
        self.state_key = ""

    def _inputs(self) -> dict[str, Any]:
        return self.data_from_federation["inputs"]

    def _publications(self) -> dict[str, Any]:
        return self.data_to_federation["publications"]

    def create_federate(
        self,
        scenario_name: str = "",
        use_meta_db: str = "mongo",
        use_data_db: str = "postgres",
    ) -> None:
        """Create the CST federate, find its HELICS keys, build the HEMS."""
        super().create_federate(scenario_name, use_meta_db, use_data_db)

        document = self.metadata_manager.read("custom_metadata", self.federate_name)
        settings = settings_from_document(self.federate_name, document or {})
        self.iterate = settings.iterate

        pubs = self._publications()
        self.load_key = self.find_key(pubs, "active_power")
        self.reactive_power_key = self.find_key(pubs, "reactive_power")
        self.state_key = self.find_key(pubs, "state")
        request_key = self.find_key(pubs, "request")
        # A request asks something of the battery: sent once per change, not per round.
        self.publish_once = {request_key}

        inputs = self.data_from_federation["inputs"]
        self.hems = Hems(
            make_strategy(settings.strategy),
            HelicsIn(
                self._inputs, self.find_key(inputs, "envelope_state"), EnvelopeState
            ),
            HelicsIn(self._inputs, self.find_key(inputs, "state"), BatteryState),
            HelicsOut(self._publications, request_key),
            Trace(logger.info),
        )
        logger.info(
            f"[{self.federate_name}] strategy {settings.strategy}, "
            f"{'iterating' if self.iterate else 'plain HELICS (one step of lag)'}, "
            f"dt={int(self.period)}s."
        )

    def begin_step(self) -> None:
        """A new time was granted: forget what the last step settled."""
        assert self.hems is not None, "create_federate must run first"
        self.iteration = 0
        self.hems.start_step(self.granted_time)

    def update_internal_model(self) -> None:
        """One round: read the devices, decide, queue the request and the grid power."""
        assert self.hems is not None and self.federate_name is not None
        t = self.granted_time
        self.hems.turn(t, self.iteration)
        report = self.hems.report(t, self.iteration + 1)
        self.iteration += 1

        reactive_var = self.hems.envelope.reactive_var if self.hems.envelope else 0.0
        record = report_record(
            report,
            self.federate_name,
            int(self.period),
            reactive_var,
            self.hems.battery,
            self.hems.envelope,
            self.iterate,
        )
        publications = self._publications()
        publications[self.load_key] = report.total_w
        publications[self.reactive_power_key] = reactive_var
        publications[self.state_key] = json.dumps(record)


def parse_args() -> argparse.Namespace:
    """Read the scenario and federate name composegen put on the CLI."""
    parser = argparse.ArgumentParser(description="HEMS federate using CST")
    parser.add_argument("--scenario", type=str, required=True, help="CST scenario name")
    parser.add_argument(
        "--federate_name",
        type=str,
        required=True,
        help="Federate name matching meta_store entry (e.g. building-hems_6)",
    )
    args, _ = parser.parse_known_args()
    return args


def get_db_backends_from_env() -> tuple[str, str]:
    """Read DB backends from environment variables set by composegen."""
    use_meta_db = os.getenv("CST_USE_META_DB")
    use_data_db = os.getenv("CST_USE_DATA_DB")
    if not use_meta_db or not use_data_db:
        raise ValueError(
            "Missing DB backend env vars. Expected CST_USE_META_DB and "
            "CST_USE_DATA_DB from experiment general config."
        )
    return use_meta_db, use_data_db


def main() -> None:
    """Run one HEMS federate, taking the names from the CLI."""
    args = parse_args()
    use_meta_db, use_data_db = get_db_backends_from_env()
    HemsFederate(args.federate_name).run(
        args.scenario, use_meta_db=use_meta_db, use_data_db=use_data_db
    )


if __name__ == "__main__":
    main()
