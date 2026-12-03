"""Battery federate entry point: a storage device that answers a power request.

It takes the HEMS's request, cuts it to what the battery can do, and answers with the
power that really flowed and its state of charge. It decides nothing. The model is the
plain `Battery` of `federates/building_hems/devices.py`; a different model, or a real
battery in the lab, only has to read the same `request` and publish the same
`BatteryState` (`contract.py`).

    in   `request`  double, W   power wanted, positive = charge
    out  `state`    string      a `BatteryState` as JSON

Usage:
    python main.py --scenario TestGrid_20260804_120000 --federate_name battery_6
"""

import argparse
import logging
import os
from dataclasses import dataclass
from typing import Any

from contract import to_json
from devices import Battery
from iterating import IteratingFederate

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BatterySettings:
    capacity_kwh: float
    max_power_w: float


def battery_settings(federate_name: str, document: dict[str, Any]) -> BatterySettings:
    """Read what composegen stored. Raises naming the missing key."""
    missing = [k for k in ("capacity_kwh", "max_power_kw") if not document.get(k)]
    if missing:
        raise ValueError(
            f"No battery settings in the metadata store for '{federate_name}' "
            f"(missing {missing}). Ensure composegen ran with 'capacity' and 'power' "
            f"set on this battery."
        )
    return BatterySettings(
        float(document["capacity_kwh"]), float(document["max_power_kw"]) * 1000.0
    )


class BatteryFederate(IteratingFederate):
    """Battery federate using CST for lifecycle/time management."""

    def __init__(self, federate_name: str):
        """Bind to a federate name; the battery is built in `create_federate`."""
        super().__init__(federate_name)
        self.battery: Battery | None = None
        self.request_key = ""
        self.state_key = ""
        self.answered_w: float | None = None

    def create_federate(
        self,
        scenario_name: str = "",
        use_meta_db: str = "mongo",
        use_data_db: str = "postgres",
    ) -> None:
        """Create the CST federate, find its HELICS keys, build the battery."""
        super().create_federate(scenario_name, use_meta_db, use_data_db)

        document = self.metadata_manager.read("custom_metadata", self.federate_name)
        settings = battery_settings(self.federate_name, document or {})
        self.iterate = bool((document or {}).get("iterate", True))
        self.battery = Battery(
            settings.capacity_kwh, settings.max_power_w, step_s=float(self.period)
        )
        self.request_key = self.find_key(self.data_from_federation["inputs"], "request")
        self.state_key = self.find_key(self.data_to_federation["publications"], "state")
        logger.info(
            f"[{self.federate_name}] {settings.capacity_kwh} kWh, "
            f"{settings.max_power_w:.0f} W, request {self.request_key}, "
            f"state {self.state_key}"
        )

    def begin_step(self) -> None:
        """A new time was granted: what the last step answered becomes real."""
        assert self.battery is not None, "create_federate must run first"
        if self.granted_time > 0:
            self.battery.commit()
        self.answered_w = None

    def update_internal_model(self) -> None:
        """Answer the request as it stands, once per request.

        Before the first request an input reads as an empty list or 0.0; a list is
        waited out. Answering the same request again would only keep the iteration
        going.
        """
        assert self.battery is not None
        request = self.data_from_federation["inputs"].get(self.request_key)
        if not isinstance(request, (int, float)) or request == self.answered_w:
            return
        state = self.battery.answer(self.granted_time, float(request))
        self.answered_w = float(request)
        self.data_to_federation["publications"][self.state_key] = to_json(state)
        logger.info(
            f"t={self.granted_time:.0f}s  request={state.requested_w:.0f} W  "
            f"power={state.power_w:.0f} W  soc={state.soc:.2f}"
        )


def parse_args() -> argparse.Namespace:
    """Read the scenario and federate name composegen put on the CLI."""
    parser = argparse.ArgumentParser(description="Battery federate using CST")
    parser.add_argument("--scenario", type=str, required=True, help="CST scenario name")
    parser.add_argument(
        "--federate_name",
        type=str,
        required=True,
        help="Federate name matching meta_store entry (e.g. battery_6)",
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
    """Run one battery federate, taking the names from the CLI."""
    args = parse_args()
    use_meta_db, use_data_db = get_db_backends_from_env()
    BatteryFederate(args.federate_name).run(
        args.scenario, use_meta_db=use_meta_db, use_data_db=use_data_db
    )


if __name__ == "__main__":
    main()
