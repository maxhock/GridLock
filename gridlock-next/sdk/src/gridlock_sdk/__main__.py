"""Entry point of every simulator process: `python -m gridlock_sdk SPEC`.

Results go to stdout and everything else to stderr, so whoever started the process
receives both while it runs, no matter on which machine.
"""

import argparse
import logging
import os
import sys
import threading
from pathlib import Path
from typing import TextIO

from gridlock_sdk.host import run_process
from gridlock_sdk.spec import read_spec


def main() -> None:
    """Run the process described by a spec file."""
    results = _claim_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--broker", required=True, metavar="HOST:PORT")
    parser.add_argument("--port", type=int, required=True, help="port to listen on")
    parser.add_argument(
        "--exit-with-stdin",
        action="store_true",
        help="end when stdin closes, which happens when the starter dies or is cut off",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    if args.exit_with_stdin:
        threading.Thread(target=_exit_with_stdin, daemon=True).start()
    host, _, port = args.broker.rpartition(":")
    run_process(read_spec(args.spec), (host, int(port)), args.port, results)
    results.close()


def _claim_stdout() -> TextIO:
    """Keep stdout for the results; what a library prints there goes to the log."""
    results = os.fdopen(os.dup(1), "w", newline="", encoding="utf-8")
    os.dup2(2, 1)
    return results


def _exit_with_stdin() -> None:
    while os.read(0, 4096):
        pass
    print("The core is gone; stopping.", file=sys.stderr, flush=True)
    # The main thread may be deep in a solver or in HELICS and would not notice.
    os._exit(1)


if __name__ == "__main__":
    main()
