"""The HELICS broker of a run."""

from collections.abc import Iterator
from contextlib import contextmanager

import helics as h

from gridlock.errors import RunError


@contextmanager
def broker(federates: int, port: int, everywhere: bool) -> Iterator[None]:
    """Run a broker that waits for this many federates.

    It uses `port` and the next one, on this computer only unless `everywhere`: HELICS
    does not check who connects.
    """
    # Global time: the broker alone decides when a round is over. By default the
    # federates agree among themselves, and those that wait keep sending each other the
    # same requests: each burns a third of a core until the slowest one is done.
    options = f"--federates={federates} --port={port} --globaltime --loglevel=no_print"
    if everywhere:
        options += " --ipv4"
    handle = h.helicsCreateBroker("zmq", "", options)
    try:
        if not h.helicsBrokerIsConnected(handle):
            raise RunError(
                f"the HELICS broker did not start on ports {port} and {port + 1}; "
                "another program may have taken one of them"
            )
        yield
    finally:
        h.helicsBrokerDisconnect(handle)
        h.helicsBrokerDestroy(handle)
