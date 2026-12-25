"""The controller: from the states of a home's devices to storage set points."""

from collections.abc import Mapping
from datetime import datetime

import numpy as np
from gridlock_sdk import Context, Model, Value

from gridlock_hems.mpc import Array, optimise
from gridlock_hems.rules import self_consumption
from gridlock_hems.storage import Storage

STATE = "/state"


class Hems(Model):
    """Commands the storages of one home."""

    def __init__(self, context: Context) -> None:
        """Check that the configuration makes sense as a whole."""
        super().__init__(context)
        config = context.config
        self._controls: list[str] = config["controls"]
        self._strategy: str = config["strategy"]
        # The rule looks at nothing but the current step, whatever horizon is given.
        self._horizon: int = config["horizon"] if self._strategy == "mpc" else 1
        self._step = 0
        self._recorded: dict[str, float] = {}
        if not self._controls:
            raise ValueError(f"{context.name}: 'controls' lists no storage")
        if self._strategy == "mpc":
            self._import_price = self._read_import_price()
            self._export_price = self._read_export_price()

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Remember where in the tariff this step is."""
        self._step = step
        return {}

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Choose the set points of this step."""
        states = {
            port.removesuffix(STATE): state
            for port, state in inputs.items()
            if isinstance(state, dict)
        }
        storages = self._storages(states)
        net_load_w = self._net_load(states)
        if self._strategy == "mpc":
            setpoints_w = self._plan(net_load_w, storages)
        else:
            setpoints_w = self_consumption(
                net_load_w[0], storages, self.context.clock.step_h
            )
            self._recorded = {"planned_grid_w": net_load_w[0] + sum(setpoints_w)}
        return {
            f"{device}/setpoint_w": setpoint_w
            for device, setpoint_w in zip(self._controls, setpoints_w, strict=True)
        }

    def end_step(self) -> Mapping[str, float]:
        """Record what the controller expects of this step and of the horizon."""
        return self._recorded

    def _plan(self, net_load_w: Array, storages: list[Storage]) -> list[float]:
        step_h = self.context.clock.step_h
        plan = optimise(
            net_load_w,
            storages,
            self._import_price[self._step : self._step + self._horizon],
            self._export_price,
            step_h,
            self.context.config["max_import"],
        )
        self._recorded = {
            "planned_grid_w": plan.grid_w[0],
            "planned_import_wh": np.maximum(plan.grid_w, 0.0).sum() * step_h,
            "planned_cost_eur": plan.cost_eur,
        }
        return (plan.charge_w[:, 0] - plan.discharge_w[:, 0]).tolist()

    def _storages(self, states: Mapping[str, dict]) -> list[Storage]:
        """Return the controlled storages, refusing what cannot be planned."""
        for device in self._controls:
            kind = states[device]["kind"] if device in states else "nothing"
            if kind != "storage":
                raise ValueError(
                    f"{self.context.name}: cannot control '{device}': it reports "
                    f"{kind}, not a storage"
                )
        for device, state in states.items():
            if state["kind"] == "storage" and device not in self._controls:
                raise ValueError(
                    f"{self.context.name}: storage '{device}' is not in 'controls', so "
                    "its power in the coming steps is unknown"
                )
        return [Storage.from_state(states[device]) for device in self._controls]

    def _net_load(self, states: Mapping[str, dict]) -> Array:
        """Sum the forecasts of everything that is not controlled, in W."""
        total = np.zeros(self._horizon)
        for device, state in states.items():
            if state["kind"] == "storage":
                continue
            if state["kind"] != "forecast":
                raise ValueError(
                    f"{self.context.name}: '{device}' reports an unknown kind of "
                    f"state '{state['kind']}'"
                )
            forecast = state["forecast_w"][: self._horizon]
            if len(forecast) < self._horizon:
                raise ValueError(
                    f"{self.context.name}: '{device}' forecasts {len(forecast)} steps, "
                    f"the horizon is {self._horizon}"
                )
            total += forecast
        return total

    def _read_import_price(self) -> Array:
        """Return the import price of every step that a plan can reach."""
        fixed = self.context.config["import_price_eur_per_kwh"]
        tariff = self.context.series.get("tariff")
        if (fixed is None) == (tariff is None):
            raise ValueError(
                f"{self.context.name}: strategy mpc needs exactly one of 'tariff' and "
                "'import_price_eur_per_kwh'"
            )
        if tariff is not None:
            return np.array(tariff["import_price"])
        return np.full(self.context.clock.steps + self._horizon - 1, float(fixed))

    def _read_export_price(self) -> float:
        price = self.context.config["export_price_eur_per_kwh"]
        if price is None:
            raise ValueError(
                f"{self.context.name}: strategy mpc needs 'export_price_eur_per_kwh' "
                "(0 if feeding in pays nothing)"
            )
        return float(price)
