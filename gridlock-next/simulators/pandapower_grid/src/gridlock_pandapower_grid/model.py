"""The grid as a GridLock model."""

import copy
import re
from collections.abc import Mapping
from datetime import datetime
from functools import lru_cache

import numpy as np
import pandapower as pp
from gridlock_sdk import Context, Model, Value
from pandapower.auxiliary import ControllerNotConverged

from gridlock_pandapower_grid.powerflow import make_solver

_LOAD_PORT = re.compile(r"load_(\d+)/(p_w|q_var|vm_pu)")
_W_PER_MW = 1e6

# Parsing takes 30 times as long as copying, and many instances share one net file.
_read_net = lru_cache(maxsize=8)(pp.from_json)


class PandapowerGrid(Model):
    """One prepared pandapower net, driven at its loads and its slack."""

    def __init__(self, context: Context) -> None:
        """Load the net and resolve every port to a position in its load table."""
        super().__init__(context)
        self._net = net = copy.deepcopy(_read_net(context.config["net"]))
        self._slack_vm_pu = net.ext_grid.vm_pu.to_numpy(copy=True)
        self._inputs = self._load_ports(context.inputs - {"slack/vm_pu"})
        self._outputs = self._load_ports(context.outputs - {"p_w", "q_var"})
        self._solver = make_solver(net)
        self._step = 0
        self._voltages = np.ones(len(net.load))

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Remember the step for error messages."""
        self._step = step
        return {}

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Run the power flow for the given load powers and slack voltage."""
        net = self._net
        power = {"p_w": np.zeros(len(net.load)), "q_var": np.zeros(len(net.load))}
        for port, (position, quantity) in self._inputs.items():
            power[quantity][position] = inputs[port]
        net.load["p_mw"] = power["p_w"] / _W_PER_MW
        net.load["q_mvar"] = power["q_var"] / _W_PER_MW
        # Nested grids learn their slack voltage only from the second round on.
        net.ext_grid["vm_pu"] = inputs.get("slack/vm_pu", self._slack_vm_pu)
        try:
            voltages, slack = self._solver.solve()
        except (pp.LoadflowNotConverged, ControllerNotConverged) as error:
            raise RuntimeError(self._divergence(error)) from error
        self._voltages = voltages
        return {
            "p_w": slack.real * _W_PER_MW,
            "q_var": slack.imag * _W_PER_MW,
            **{
                port: float(voltages[position])
                for port, (position, _) in self._outputs.items()
            },
        }

    def end_step(self) -> Mapping[str, float]:
        """Commit tap positions; return voltages, loadings and losses."""
        self._solver.finish()
        net = self._net
        # Voltages others read are recorded with their port, under the same name.
        results = {
            port: float(voltage)
            for index, voltage in zip(net.load.index, self._voltages, strict=True)
            if (port := f"load_{index}/vm_pu") not in self._outputs
            and np.isfinite(voltage)
        }
        branches = [net.res_line, net.res_trafo, net.res_trafo3w, net.res_impedance]
        results["losses_w"] = _W_PER_MW * sum(b.pl_mw.sum() for b in branches)
        lines = net.res_line.loading_percent.dropna()
        if len(lines):
            results["max_line_loading_percent"] = lines.max()
        trafos = [net.res_trafo.loading_percent, net.res_trafo3w.loading_percent]
        highest = [table.max() for table in trafos if table.notna().any()]
        if highest:
            results["max_trafo_loading_percent"] = max(highest)
        if self.context.config["record_lines"]:
            for index, loading in lines.items():
                results[f"line_{index}/loading_percent"] = loading
        if net.controller.in_service.any():
            for name in ("trafo", "trafo3w"):
                for index, position in net[name].tap_pos.dropna().items():
                    results[f"{name}_{index}/tap_pos"] = float(position)
        return results

    def _load_ports(self, ports: frozenset[str]) -> dict[str, tuple[int, str]]:
        """Map ports to (position in the load table, quantity)."""
        positions = {index: row for row, index in enumerate(self._net.load.index)}
        resolved = {}
        # Sorted, because set order differs between runs.
        for port in sorted(ports):
            match = _LOAD_PORT.fullmatch(port)
            if match is None:
                raise ValueError(f"{self.context.name}: unknown port '{port}'")
            index = int(match[1])
            if index not in positions:
                raise ValueError(f"{self.context.name}: the net has no load {index}")
            resolved[port] = (positions[index], match[2])
        return resolved

    def _divergence(self, error: Exception) -> str:
        net = self._net
        largest = net.load.p_mw.abs().idxmax()
        return (
            f"{self.context.name}: the power flow has no solution in step "
            f"{self._step} ({error}). Total load {net.load.p_mw.sum() * 1e3:.1f} kW, "
            f"{net.load.q_mvar.sum() * 1e3:.1f} kvar; largest is load {largest} with "
            f"{net.load.p_mw[largest] * 1e3:.1f} kW; slack at "
            f"{net.ext_grid.vm_pu.min():.4f} pu; lowest load voltage of the last "
            f"solution {np.nanmin(self._voltages):.4f} pu. "
            "The load probably exceeds what the grid can carry."
        )
