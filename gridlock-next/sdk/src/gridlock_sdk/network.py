"""Which address other machines reach this one at, and whether they really do.

Run as `python -m gridlock_sdk.network CORE_HOST CORE_PORT OWN_PORT...` it tests the two
connections every process needs, and that no other program uses one of its own ports.
HELICS itself waits silently if a connection is blocked.
"""

import argparse
import contextlib
import socket
import sys
from collections.abc import Sequence

_TIMEOUT_S = 10.0


def own_address(peer: str) -> str:
    """Return the address of the interface that leads to a peer; sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((peer, 9))
        return probe.getsockname()[0]


def check(
    host: str, port: int, own_ports: Sequence[int], timeout_s: float = _TIMEOUT_S
) -> str | None:
    """Listen on every port and be connected to on the first; return what fails."""
    try:
        own = own_address(host)
    except OSError as error:
        return f"no way to the core at {host}: {error}"
    with contextlib.ExitStack() as listening:
        servers = []
        for own_port in own_ports:
            try:
                server = socket.create_server((own, own_port))
            except OSError as error:
                return f"cannot listen on port {own_port} of {own}: {error}"
            servers.append(listening.enter_context(server))
        return _connect_both_ways((host, port), servers[0], timeout_s)


def _connect_both_ways(
    core: tuple[str, int], server: socket.socket, timeout_s: float
) -> str | None:
    own, own_port = server.getsockname()
    server.settimeout(timeout_s)
    try:
        with socket.create_connection(core, timeout_s) as connection:
            connection.sendall(f"{own} {own_port}\n".encode())
            server.accept()[0].close()
    except TimeoutError:
        return (
            f"no connection between {own}:{own_port} and the core at "
            f"{core[0]}:{core[1]} within {timeout_s:g} s, in one of the directions"
        )
    except OSError as error:
        return f"cannot connect to the core at {core[0]}:{core[1]}: {error}"
    return None


def main() -> None:
    """Exit with the reason if the core and this machine cannot reach each other."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("port", type=int)
    parser.add_argument("own_ports", type=int, nargs="+", metavar="own_port")
    args = parser.parse_args()
    sys.exit(check(args.host, args.port, args.own_ports))


if __name__ == "__main__":
    main()
