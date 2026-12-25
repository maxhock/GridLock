"""Toy models that close a voltage/power loop, for the HELICS test."""

from gridlock_sdk import Model


class Consumer(Model):
    def solve(self, inputs):
        vm = inputs.get("vm_pu", 1.0)
        return {"p_w": self.context.config["p"] * (1 + 0.05 / vm**2)}


class Source(Model):
    def solve(self, inputs):
        return {"vm_pu": 1.02 - 2e-5 * inputs["p_w"]}


class Broken(Model):
    def solve(self, inputs):
        raise RuntimeError("boom")


class Restless(Model):
    count = 0.0

    def solve(self, inputs):
        self.count += 1000
        return {"p_w": self.count}
