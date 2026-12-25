"""The HELICS broker of a run, on ports no other run uses."""

import random
import socket
from collections.abc import Iterator
from contextlib import contextmanager

import helics as h

from gridlock.errors import RunError

# Below the range the systems hand out for outgoing connections (32768 on Linux).
_PORTS = range(12000, 32000)
_ATTEMPTS = 50


@contextmanager
def broker(federates: int) -> Iterator[int]:
    """Run a broker that waits for this many federates; yield its port."""
    port = _free_ports(federates)
    # Global time: the broker alone decides when a round is over. By default the
    # federates agree among themselves, and those that wait keep sending each other the
    # same requests: each burns a third of a core until the slowest one is done.
    options = f"--federates={federates} --port={port} --globaltime --loglevel=no_print"
    handle = h.helicsCreateBroker("zmq", "", options)
    try:
        if not h.helicsBrokerIsConnected(handle):
            raise RunError(f"the HELICS broker did not start on port {port}")
        yield port
    finally:
        h.helicsBrokerDisconnect(handle)
        h.helicsBrokerDestroy(handle)


def _free_ports(federates: int) -> int:
    """Find a block of free ports: two for the broker and two for each federate.

    HELICS counts the ports of its federates up from the broker's. A random block
    keeps runs that start at the same moment apart.
    """
    size = 10 + 2 * federates
    for _ in range(_ATTEMPTS):
        first = random.randrange(_PORTS.start, _PORTS.stop - size)
        if all(_is_free(port) for port in range(first, first + size)):
            return first
    raise RunError(f"found no {size} free ports in a row in {_PORTS}")


def _is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True
