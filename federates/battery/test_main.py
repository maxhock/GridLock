"""The battery federate without a HELICS federation: settings, keys and the answers."""

import json

import pytest

from contract import BatteryState, from_json
from devices import Battery
from main import BatteryFederate, battery_settings

REQUEST_KEY = "g/hems_6/request"
STATE_KEY = "g/battery_6/state"


def _federate() -> BatteryFederate:
    """A 2 kWh, 1 kW battery wired to plain dicts instead of HELICS."""
    federate = BatteryFederate("g.battery_6")
    federate.period = 3600
    federate.granted_time = 0
    federate.battery = Battery(2.0, 1000.0, step_s=3600.0)
    federate.request_key, federate.state_key = REQUEST_KEY, STATE_KEY
    federate.data_from_federation = {"inputs": {REQUEST_KEY: []}}
    federate.data_to_federation = {"publications": {STATE_KEY: None}}
    return federate


def _published(federate: BatteryFederate) -> BatteryState | None:
    raw = federate.data_to_federation["publications"][STATE_KEY]
    return None if raw is None else from_json(BatteryState, raw)


def test_settings_convert_kilowatts_and_name_what_is_missing() -> None:
    settings = battery_settings("b", {"capacity_kwh": 2.0, "max_power_kw": 1.0})
    assert (settings.capacity_kwh, settings.max_power_w) == (2.0, 1000.0)

    with pytest.raises(ValueError, match="max_power_kw"):
        battery_settings("b", {"capacity_kwh": 2.0})


def test_it_waits_for_a_request_and_then_answers_it() -> None:
    federate = _federate()
    federate.begin_step()
    federate.update_internal_model()
    assert _published(federate) is None  # an unset input reads as a list

    federate.data_from_federation["inputs"][REQUEST_KEY] = -400.0
    federate.update_internal_model()

    state = _published(federate)
    assert state is not None
    assert (state.time, state.requested_w, state.power_w) == (0, -400.0, -400.0)


def test_one_answer_per_request_or_the_iteration_would_never_end() -> None:
    federate = _federate()
    federate.begin_step()
    federate.data_from_federation["inputs"][REQUEST_KEY] = 300.0
    federate.update_internal_model()
    federate.data_to_federation["publications"][STATE_KEY] = None  # sent

    federate.update_internal_model()
    assert _published(federate) is None

    federate.data_from_federation["inputs"][REQUEST_KEY] = 100.0
    federate.update_internal_model()
    state = _published(federate)
    assert state is not None and state.requested_w == 100.0


def test_a_step_is_committed_when_the_next_one_begins() -> None:
    federate = _federate()
    federate.begin_step()
    federate.data_from_federation["inputs"][REQUEST_KEY] = 1000.0
    federate.update_internal_model()
    assert federate.battery is not None and federate.battery.soc == 0.5

    federate.granted_time = 3600
    federate.begin_step()

    assert federate.battery.soc > 0.5
    assert federate.answered_w is None  # the same request is answered again next step


def test_the_state_is_plain_json() -> None:
    federate = _federate()
    federate.begin_step()
    federate.data_from_federation["inputs"][REQUEST_KEY] = 0.0
    federate.update_internal_model()

    record = json.loads(federate.data_to_federation["publications"][STATE_KEY])
    assert set(record) == {
        "time", "requested_w", "power_w", "soc", "max_charge_w", "max_discharge_w"
    }  # fmt: skip
