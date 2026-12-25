"""Cost-optimal schedule of storages over a horizon: a linear program in CVXPY."""

from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

import cvxpy as cp
import numpy as np
from numpy.typing import NDArray

from gridlock_hems.storage import Storage

Array = NDArray[np.float64]

# Weight of the preference among equally cheap plans. Far below any price
# difference that matters, far above the solver's tolerance.
TIE_BREAK_EUR_PER_KWH = 1e-4
# Far above retail prices, so the limit yields only when it cannot be kept.
OVER_LIMIT_EUR_PER_KWH = 10.0
# Prices reach the solver per MWh: in EUR/kWh the tie-break would drown in HiGHS'
# absolute tolerance of 1e-7.
KWH_PER_MWH = 1000.0
W_PER_KW = 1000.0
NEGLIGIBLE_W = 1e-3


@dataclass(frozen=True)
class Plan:
    """The optimal schedule, one entry per step."""

    charge_w: Array
    """Charging power per storage (row) and step (column)."""
    discharge_w: Array
    """Discharging power per storage and step."""
    grid_w: Array
    """Exchange with the grid, positive draws."""
    cost_eur: float
    """Import cost minus export revenue over the horizon."""


def optimise(
    net_load_w: Array,
    storages: Sequence[Storage],
    import_price: Array,
    export_price: float,
    step_h: float,
    max_import_w: float | None = None,
) -> Plan:
    """Return the cheapest schedule; prices are in EUR/kWh.

    Energy left at the end is worth what it saves at the average import price, and
    never less than nothing. The result depends on nothing but the arguments.
    """
    limit_w = np.inf if max_import_w is None else max_import_w
    # Where exporting earns more than importing costs, a linear program would do both
    # at once without bound. Binaries would forbid it but can take HiGHS seconds instead
    # of milliseconds, so the direction the home has anyway sets one price. That never
    # makes a plan look cheaper than it is.
    inverted = import_price < export_price
    one_price = np.where(net_load_w > 0, import_price, export_price)
    buy = np.where(inverted, one_price, import_price)
    sell = np.where(inverted, one_price, export_price)
    program = _program(len(storages), len(net_load_w))
    program.set_load(net_load_w, limit_w, storages)
    program.set_storages(storages, step_h)
    program.set_prices(buy, sell, max(float(import_price.mean()), 0.0))
    charge_w, discharge_w = program.solve()
    # Where consuming earns money, the program wastes energy by charging and
    # discharging at once. Each pass settles such steps for the stronger direction;
    # the usual plan has none and is solved once.
    while (both := np.minimum(charge_w, discharge_w) > NEGLIGIBLE_W).any():
        charging = charge_w >= discharge_w
        program.forbid(charge=both & ~charging, discharge=both & charging)
        charge_w, discharge_w = program.solve()

    grid_w = net_load_w + (charge_w - discharge_w).sum(axis=0)
    paid = np.where(grid_w > 0, import_price, export_price)
    cost_eur = float(paid @ grid_w) * step_h / W_PER_KW
    return Plan(charge_w, discharge_w, grid_w, cost_eur)


@cache
def _program(storages: int, steps: int) -> "_Program":
    """Share one compiled program among all homes of the same shape."""
    return _Program(storages, steps)


class _Program:
    """The linear program in kW and kWh. Every number is a parameter set per solve."""

    def __init__(self, storages: int, steps: int) -> None:
        schedule = (storages, steps)
        self.net_load = cp.Parameter(steps)
        self.max_import = cp.Parameter(steps, nonneg=True)
        self.import_cost = cp.Parameter(steps)
        self.export_cost = cp.Parameter(steps)
        self.stored_worth = cp.Parameter(storages)

        column = (storages, 1)
        self.start_energy = cp.Parameter(column)
        self.min_energy = cp.Parameter(column)
        self.max_energy = cp.Parameter(column)
        self.max_charge = cp.Parameter(schedule, nonneg=True)
        self.max_discharge = cp.Parameter(schedule, nonneg=True)
        self.stored_kwh_per_kw = cp.Parameter(column, nonneg=True)
        self.drained_kwh_per_kw = cp.Parameter(column, nonneg=True)

        self.charge = cp.Variable(schedule, nonneg=True)
        self.discharge = cp.Variable(schedule, nonneg=True)
        energy = cp.Variable(schedule)
        grid_import = cp.Variable(steps, nonneg=True)
        grid_export = cp.Variable(steps, nonneg=True)
        over_limit = cp.Variable(steps, nonneg=True)

        cost = (
            self.import_cost @ grid_import
            + self.export_cost @ grid_export
            - self.stored_worth @ energy[:, -1]
            + OVER_LIMIT_EUR_PER_KWH * KWH_PER_MWH * cp.sum(over_limit)
            + TIE_BREAK_EUR_PER_KWH * KWH_PER_MWH * cp.sum(self.charge + self.discharge)
        )
        constraints = [
            grid_import - grid_export
            == self.net_load + cp.sum(self.charge - self.discharge, axis=0),
            grid_import <= self.max_import + over_limit,
            cp.diff(cp.hstack([self.start_energy, energy]), axis=1)
            == cp.multiply(self.stored_kwh_per_kw, self.charge)
            - cp.multiply(self.drained_kwh_per_kw, self.discharge),
            energy >= self.min_energy,
            energy <= self.max_energy,
            self.charge <= self.max_charge,
            self.discharge <= self.max_discharge,
        ]
        self.problem = cp.Problem(cp.Minimize(cost), constraints)

    def set_load(
        self, net_load_w: Array, limit_w: float, storages: Sequence[Storage]
    ) -> None:
        """Set the uncontrolled load and the most the home should draw."""
        # A finite stand-in for "no limit": more than this cannot be drawn.
        charge_w = sum(s.rated_charge_w for s in storages)
        possible_w = np.maximum(net_load_w, 0.0) + charge_w
        self.net_load.value = net_load_w / W_PER_KW
        self.max_import.value = np.minimum(possible_w, limit_w) / W_PER_KW

    def set_storages(self, storages: Sequence[Storage], step_h: float) -> None:
        """Set limits, efficiencies and the energy now stored."""

        def column(values: list[float]) -> Array:
            return np.array(values).reshape(-1, 1)

        # A storage may be slightly outside its limits (rounding, standing losses).
        # Its present energy then is the limit, so that a plan always exists.
        lowest_wh = column([min(s.min_energy_wh, s.energy_wh) for s in storages])
        highest_wh = column([max(s.max_energy_wh, s.energy_wh) for s in storages])
        self.start_energy.value = column([s.energy_wh for s in storages]) / W_PER_KW
        self.min_energy.value = lowest_wh / W_PER_KW
        self.max_energy.value = highest_wh / W_PER_KW

        steps = self.charge.shape[1]
        self.max_charge.value = _power_limits_kw(
            [(s.max_charge_w, s.rated_charge_w) for s in storages], steps
        )
        self.max_discharge.value = _power_limits_kw(
            [(s.max_discharge_w, s.rated_discharge_w) for s in storages], steps
        )
        charge_efficiency = column([s.charge_efficiency for s in storages])
        discharge_efficiency = column([s.discharge_efficiency for s in storages])
        self.stored_kwh_per_kw.value = step_h * charge_efficiency
        self.drained_kwh_per_kw.value = step_h / discharge_efficiency

    def set_prices(self, buy: Array, sell: Array, average_price: float) -> None:
        """Set the cost of each kW held for one step, in EUR/MWh."""
        steps = len(buy)
        # Equally cheap plans differ in this small charge on any exchange with the
        # grid, highest now: use energy at home, and rather now than later.
        exchange = TIE_BREAK_EUR_PER_KWH * (1.0 - np.arange(steps) / steps)
        self.import_cost.value = KWH_PER_MWH * (exchange + buy)
        self.export_cost.value = KWH_PER_MWH * (exchange - sell)
        # Two tie-breaks below average: at a constant price, using stored energy must
        # beat keeping it although cycling is charged with one.
        worth = KWH_PER_MWH * (average_price - 2 * TIE_BREAK_EUR_PER_KWH)
        self.stored_worth.value = worth / self.drained_kwh_per_kw.value[:, 0]

    def forbid(self, charge: NDArray[np.bool_], discharge: NDArray[np.bool_]) -> None:
        """Rule out a direction in the marked steps of each storage."""
        self.max_charge.value = np.where(charge, 0.0, self.max_charge.value)
        self.max_discharge.value = np.where(discharge, 0.0, self.max_discharge.value)

    def solve(self) -> tuple[Array, Array]:
        """Return the charging and discharging power in W."""
        # A warm start could end in another of several optima and make the result
        # depend on which home was solved before.
        self.problem.solve(solver=cp.HIGHS, warm_start=False, threads=1)
        if self.problem.status != cp.OPTIMAL:
            raise RuntimeError(f"HiGHS found no optimal plan: {self.problem.status}")
        return self.charge.value * W_PER_KW, self.discharge.value * W_PER_KW


def _power_limits_kw(limits_w: Sequence[tuple[float, float]], steps: int) -> Array:
    """Return the limit per storage and step from its (present, rated) power.

    The present limit counts for the first step only. An empty storage cannot discharge
    now, and planned as if it never could, it would never be charged for a coming peak.
    """
    present, rated = np.array(limits_w).T
    limits = np.tile(rated[:, np.newaxis], steps)
    limits[:, 0] = present
    return limits / W_PER_KW
