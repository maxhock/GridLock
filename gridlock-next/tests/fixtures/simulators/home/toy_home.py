"""A home that draws its profile, scaled with the square of the voltage."""

from gridlock_sdk import Model


class Home(Model):
    def begin_step(self, step, time):
        series = self.context.series.get("profile")
        if series:
            rows = zip(series["power_w"], series["gain"], strict=True)
            self.watts = [power * gain for power, gain in rows][step:]
        else:
            constant = self.context.config["power"]
            if constant is None:
                constant = self.context.config["annual_energy"] * 1000 / 8760
            self.watts = [constant] * (self.context.forecast_steps + 1)
        if "state" not in self.context.outputs:
            return {}
        forecast = self.watts[: self.context.forecast_steps]
        return {"state": {"kind": "forecast", "forecast_w": forecast}}

    def solve(self, inputs):
        power = self.watts[0] * inputs.get("vm_pu", 1.0) ** 2
        return {"p_w": power, "q_var": 0.0}
