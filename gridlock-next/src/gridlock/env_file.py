"""Settings that must not be in an experiment: the environment or the `.env` file."""

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def read_env(prefix: str, path: Path = ENV_FILE) -> dict[str, str]:
    """Return the variables with this prefix; the environment wins over the file."""
    values = _parse(path) if path.exists() else {}
    values |= os.environ
    return {key: text for key, text in values.items() if key.startswith(prefix)}


def _parse(path: Path) -> dict[str, str]:
    """Parse ``KEY=value`` lines; a value may be quoted, ``#`` starts a comment line."""
    values = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            # The line itself may be a password, so only its number is reported.
            raise ValueError(f"{path}, line {number}: expected KEY=value")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values
