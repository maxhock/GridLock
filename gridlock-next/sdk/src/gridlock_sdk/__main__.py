"""Entry point of every simulator process: `python -m gridlock_sdk SPEC`."""

import argparse
import logging
from pathlib import Path

from gridlock_sdk.host import run_process
from gridlock_sdk.spec import read_spec


def main() -> None:
    """Run the process described by a spec file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--broker-port", type=int, required=True)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    run_process(read_spec(args.spec), args.broker_port)


if __name__ == "__main__":
    main()
