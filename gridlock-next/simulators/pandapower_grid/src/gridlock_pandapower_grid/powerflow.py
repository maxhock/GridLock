"""Repeatable pandapower power flows, tuned for solving one net thousands of times."""

import copy
from typing import Any, Protocol

import numpy as np
import pandapower as pp
import pandas as pd
from pandapower.pypower.idx_bus import PD, QD, VA, VM

# Every load is driven with the power it really draws, so none depends on voltage.
SOLVER: dict[str, Any] = {"init": "dc", "voltage_depend_loads": False}

# Elements pandapower expands into helper elements around every power flow, or solves
# for a control variable. Its recycling of matrices does not cover them.
_NOT_RECYCLABLE = ("dcline", "bus_dc", "svc", "ssc", "tcsc")


class Solver(Protocol):
    """Solves a net whose load powers and slack voltage the caller has set."""

    def solve(self) -> tuple[np.ndarray, complex]:
        """Return the voltage at every load in pu and the power of all slacks in MVA."""

    def finish(self) -> None:
        """Fill the net's result tables from the last solve and commit its state."""


def make_solver(net: pp.pandapowerNet) -> Solver:
    """Return the fastest solver that can handle everything in the net."""
    has_controllers = net.controller.in_service.any()
    if has_controllers or any(len(net[name]) for name in _NOT_RECYCLABLE):
        return ControlledSolver(net)
    return RecyclingSolver(net)


class RecyclingSolver:
    """Newton-Raphson that keeps the admittance matrix and skips the result tables.

    Building the matrix and writing the result tables is most of a `runpp`, and neither
    is needed while grid levels still negotiate a step. Every solve starts from the
    no-load solution, so its result does not depend on what was solved before.
    """

    def __init__(self, net: pp.pandapowerNet) -> None:
        """Build the matrices with one full power flow of the net as it is."""
        self._net = net
        pp.runpp(net, only_v_results=False, **SOLVER)
        self._start = net._ppc["bus"][:, [VM, VA]].copy()
        self._load_rows = net._pd2ppc_lookups["bus"][net.load.bus.to_numpy()]

    def solve(self) -> tuple[np.ndarray, complex]:
        """See `Solver.solve`."""
        self._run(only_voltages=True)
        solution = self._net._ppc["internal"]
        ref, voltage, bus = solution["ref"], solution["V"], solution["bus"]
        injected = voltage[ref] * np.conj(solution["Ybus"][ref] @ voltage)
        # Loads at the slack bus itself never enter the network, but the slack
        # feeds them all the same.
        local = bus[ref, PD] + 1j * bus[ref, QD]
        slack = complex(np.sum(injected * solution["baseMVA"] + local))
        return self._net._ppc["bus"][self._load_rows, VM], slack

    def finish(self) -> None:
        """See `Solver.finish`."""
        self._run(only_voltages=False)

    def _run(self, only_voltages: bool) -> None:
        net = self._net
        net._ppc["bus"][:, [VM, VA]] = self._start
        net._options["only_v_results"] = only_voltages
        # "gen" rereads the slack voltage.
        pp.runpp(net, recycle={"bus_pq": True, "gen": True, "trafo": False})
        # Without result tables pandapower reports divergence only by this flag.
        if not net._ppc["success"]:
            raise pp.LoadflowNotConverged(
                f"no solution after {net._ppc['iterations']} iterations"
            )


class ControlledSolver:
    """Full power flow including pandapower's controllers, such as tap changers.

    A tap position is state: it moves on from where the last step left it. Every solve
    therefore starts from the state committed by `finish`.
    """

    def __init__(self, net: pp.pandapowerNet) -> None:
        """Commit the net's initial state."""
        self._net = net
        self._commit()

    def solve(self) -> tuple[np.ndarray, complex]:
        """See `Solver.solve`."""
        net = self._net
        for name, table in self._tables.items():
            net[name] = table.copy()
        for index, attributes in self._controllers.items():
            controller = net.controller.at[index, "object"]
            controller.__dict__ = self._copy(attributes)
        pp.runpp(net, run_control=True, **SOLVER)
        voltages = net.res_bus.vm_pu.loc[net.load.bus].to_numpy()
        slack = net.res_ext_grid
        return voltages, complex(slack.p_mw.sum(), slack.q_mvar.sum())

    def finish(self) -> None:
        """See `Solver.finish`; the last solve already filled the tables."""
        self._commit()

    def _commit(self) -> None:
        net = self._net
        self._tables = {
            name: table.copy()
            for name, table in net.items()
            if isinstance(table, pd.DataFrame)
            and len(table)
            and not name.startswith(("res_", "_"))
            and name not in ("load", "ext_grid", "controller")
        }
        self._controllers = {
            index: self._copy(vars(controller))
            for index, controller in net.controller.object.items()
        }

    def _copy(self, attributes: dict[str, Any]) -> dict[str, Any]:
        # A controller may refer to its net, which must stay the same object.
        return copy.deepcopy(attributes, {id(self._net): self._net})
