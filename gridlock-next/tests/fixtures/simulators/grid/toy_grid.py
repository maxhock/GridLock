"""A lossless grid whose voltage falls with its total load."""

import json
from pathlib import Path

from gridlock_sdk import Model


class Grid(Model):
    def __init__(self, context):
        super().__init__(context)
        self.net = json.loads(Path(context.config["net"]).read_text())

    def solve(self, inputs):
        p, q = (
            sum(v for port, v in inputs.items() if port.endswith(name))
            for name in ("/p_w", "/q_var")
        )
        vm = (
            inputs.get("slack/vm_pu", 1.0)
            - p / 1e6 * self.context.config["drop_per_mw"]
        )
        self.loading = 100 * p / 1e5
        voltages = {port: vm for port in self.context.outputs if port.endswith("vm_pu")}
        return {"p_w": p, "q_var": q, **voltages}

    def end_step(self):
        return {"line_0/loading_percent": self.loading}
