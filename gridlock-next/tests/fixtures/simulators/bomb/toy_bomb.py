"""A device that fails in the second step, or before it joins the run."""

import os
import signal
import sys
import time

from gridlock_sdk import Model


class Bomb(Model):
    def __init__(self, context):
        super().__init__(context)
        if context.config["how"] == "never-join":
            sys.exit("no licence")

    def begin_step(self, step, time_):
        self.step = step
        return {}

    def solve(self, inputs):
        if self.step == 1:
            match self.context.config["how"]:
                case "raise":
                    raise ValueError("the fuse blew")
                case "die":
                    os.kill(os.getpid(), signal.SIGKILL)
                case "hang":
                    time.sleep(600)
        return {"p_w": 1.0, "q_var": 0.0}
