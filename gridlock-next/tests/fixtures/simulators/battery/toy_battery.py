"""A battery without losses that starts half full."""

from gridlock_sdk import Model


class Battery(Model):
    def __init__(self, context):
        super().__init__(context)
        self.energy = context.config["capacity"] / 2

    def begin_step(self, step, time):
        if "state" not in self.context.outputs:
            return {}
        return {"state": {"kind": "storage", "energy_wh": self.energy}}

    def solve(self, inputs):
        hours = self.context.clock.step_h
        room = self.context.config["capacity"] - self.energy
        wish = inputs.get("setpoint_w", 0.0)
        self.power = min(max(wish, -self.energy / hours), room / hours)
        return {"p_w": self.power, "q_var": 0.0}

    def end_step(self):
        self.energy += self.power * self.context.clock.step_h
        return {"energy_wh": self.energy}
