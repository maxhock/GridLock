"""Which address other machines reach this one at, and whether they really do.

Run as `python -m gridlock_sdk.network CORE_HOST CORE_PORT OWN_PORT` it tests the two
connections every process needs. HELICS itself waits silently if one is blocked.
"""

import argparse
import socket
import sys

_TIMEOUT_S = 10.0


def own_address(peer: str) -> str:
    """Return the address of the interface that leads to a peer; sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((peer, 9))
        return probe.getsockname()[0]


def check(
    host: str, port: int, own_port: int, timeout_s: float = _TIMEOUT_S
) -> str | None:
    """Connect to the core and be connected to; return what does not work."""
    try:
        own = own_address(host)
        with socket.create_server((own, own_port)) as server:
            server.settimeout(timeout_s)
            try:
                with socket.create_connection((host, port), timeout_s) as core:
                    core.sendall(f"{own} {own_port}\n".encode())
                    server.accept()[0].close()
            except TimeoutError:
                return (
                    f"no connection between {own}:{own_port} and the core at "
                    f"{host}:{port} within {timeout_s:g} s, in one of the directions"
                )
    except OSError as error:
        return f"port {own_port} here or {host}:{port} at the core: {error}"
    return None


def main() -> None:
    """Exit with the reason if the core and this machine cannot reach each other."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("port", type=int)
    parser.add_argument("own_port", type=int)
    args = parser.parse_args()
    sys.exit(check(args.host, args.port, args.own_port))


if __name__ == "__main__":
    main()
