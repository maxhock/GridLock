"""A stand-in for the OCHRE house: replays a list of loads."""

from contract import EnvelopeState


class Envelope:
    """Replays a list of house loads, one per step. Stands in for the OCHRE house."""

    def __init__(self, loads_w: list[float]):
        self.loads_w = loads_w

    def step(self, t: float, step: float) -> EnvelopeState:
        load = self.loads_w[int(t // step) % len(self.loads_w)]
        return EnvelopeState(time=t, house_load_w=load, indoor_c=20.0)
