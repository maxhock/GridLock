"""A controller that discharges the storage by what the home needs now."""

from gridlock_sdk import Model


class Ems(Model):
    def solve(self, inputs):
        forecast = inputs["site/state"]["forecast_w"]
        assert (
            len(forecast)
            == self.context.forecast_steps
            == self.context.config["horizon"]
        )
        first, *others = self.context.config["controls"]
        return {f"{first}/setpoint_w": -forecast[0]} | {
            f"{other}/setpoint_w": 0.0 for other in others
        }
