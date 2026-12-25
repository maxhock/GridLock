"""Solve a finished run once more as a single pandapower net, without co-simulation.

Runs in the environment of the pandapower simulator:
`python merged_net.py RUN_DIR POWERS_CSV VOLTAGES_CSV`. POWERS_CSV holds the recorded
powers of every device (step, instance, p_w, q_var).
"""

import json
import re
import sys
from pathlib import Path

import pandapower as pp
import pandapower.toolbox as tb
import pandas as pd

_SLACK_SOURCE = re.compile(r"(.+)/load_(\d+)/vm_pu")
_POWER_SOURCE = re.compile(r"(.+)/p_w")


def read_grids(run_dir):
    """Return the spec of every grid instance, parents first."""
    specs = [json.loads(p.read_text()) for p in run_dir.glob("spec/grid-*.json")]
    grids = {i["name"]: i for spec in specs for i in spec["instances"]}
    for grid in grids.values():
        grid["files"]["net"] = str(run_dir / grid["files"]["net"])
    return dict(sorted(grids.items(), key=lambda item: item[0].count("/")))


def merge(grids):
    """Join all nets with closed bus-bus switches; return each grid's loads in it."""
    merged, loads = None, {}
    for name, spec in grids.items():
        net = pp.from_json(spec["files"]["net"])
        if merged is None:
            merged, loads[name] = net, {i: i for i in net.load.index}
            continue
        slack = net.ext_grid.bus.iloc[0]
        net.ext_grid = net.ext_grid.drop(net.ext_grid.index)
        merged, lookup = tb.merge_nets(
            merged, net, validate=False, net2_reindex_log_level=None,
            return_net2_reindex_lookup=True,
        )  # fmt: skip
        # The lookup names only what got a new index.
        loads[name] = {i: lookup["load"].get(i, i) for i in net.load.index}
        (source,) = spec["inputs"]["slack/vm_pu"]["sources"]
        parent, index = _SLACK_SOURCE.fullmatch(source).groups()
        above = merged.load.bus[loads[parent][int(index)]]
        pp.create_switch(
            merged, above, lookup["bus"].get(slack, slack), et="b", closed=True
        )
    return merged, loads


def main(run_dir, powers_csv, voltages_csv):
    grids = read_grids(run_dir)
    net, loads = merge(grids)
    powers = pd.read_csv(powers_csv).set_index(["step", "instance"])
    rows = []
    for step in powers.index.unique("step"):
        now = powers.loc[step]
        for name, spec in grids.items():
            for index, load in loads[name].items():
                sources = spec["inputs"].get(f"load_{index}/p_w", {"sources": []})
                feeders = [_POWER_SOURCE.fullmatch(s)[1] for s in sources["sources"]]
                # A grid below is part of the merged net and brings its own loads.
                devices = [f for f in feeders if f not in grids]
                net.load.loc[load, "p_mw"] = now.p_w[devices].sum() / 1e6
                net.load.loc[load, "q_mvar"] = now.q_var[devices].sum() / 1e6
        pp.runpp(net, tolerance_mva=1e-9, voltage_depend_loads=False)
        for name in grids:
            for index, load in loads[name].items():
                vm = net.res_bus.vm_pu[net.load.bus[load]]
                rows.append([step, name, f"load_{index}/vm_pu", vm])
        rows.append([step, "", "p_w", net.res_ext_grid.p_mw.sum() * 1e6])
    table = pd.DataFrame(rows, columns=["step", "instance", "quantity", "value"])
    table.to_csv(voltages_csv, index=False)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
