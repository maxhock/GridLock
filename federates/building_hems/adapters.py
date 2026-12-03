"""The HEMS's links, backed by HELICS: the same `read` and `send` as `link.Link`.

In the playground a `Link` carries a value between roles. In a federate the value
travels through HELICS, so these classes read the federate's inputs and queue its
publications instead. `Hems` cannot tell the difference.

A state read here carries its own `time`, so the lag shows in the trace exactly as in
the playground: the HELICS delivery is whatever it is, the record says how old it is.
"""

from collections.abc import Callable
from typing import Any, Generic, TypeVar

import json

T = TypeVar("T")


class HelicsIn(Generic[T]):
    """Reads one subscription, a JSON state of type `cls`; None until one has arrived."""

    def __init__(self, inputs: Callable[[], dict[str, Any]], key: str, cls: type[T]):
        self.inputs = inputs
        self.key = key
        self.cls = cls

    def read(self, t: float) -> T | None:
        raw = self.inputs().get(self.key)
        if not (isinstance(raw, str) and raw):
            return None
        data = json.loads(raw)
        # An input nobody has published to yet reads as a bare number, not a record.
        return self.cls(**data) if isinstance(data, dict) else None


class HelicsOut:
    """Queues a number on one publication, to go out with the federate's next publish."""

    def __init__(self, publications: Callable[[], dict[str, Any]], key: str):
        self.publications = publications
        self.key = key

    def send(self, t: float, value: float) -> None:
        self.publications()[self.key] = value
