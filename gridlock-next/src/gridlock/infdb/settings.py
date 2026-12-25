"""Where InfDB is and who we are: environment variables or the ``.env`` file."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from gridlock.infdb.errors import InfdbError

ENV_FILE = Path(__file__).resolve().parents[3] / ".env"
REQUIRED = ("INFDB_HOST", "INFDB_PORT", "INFDB_DB", "INFDB_USER", "INFDB_PASSWORD")
RO_HEAT_SCHEMA = "ro_heat"


@dataclass(frozen=True)
class Settings:
    """Connection parameters of one InfDB."""

    host: str
    port: int
    database: str
    user: str
    password: str = field(repr=False)
    timeseries_schema: str = RO_HEAT_SCHEMA

    @property
    def identity(self) -> tuple[str, int, str]:
        """What tells the contents of two databases apart, for cache keys."""
        return (self.host, self.port, self.database)


def load_settings() -> Settings:
    """Read the settings; the environment wins over ``.env``."""
    values = _parse_env_file(ENV_FILE) if ENV_FILE.exists() else {}
    values |= {key: text for key, text in os.environ.items() if key.startswith("INFDB")}
    missing = [key for key in REQUIRED if not values.get(key)]
    if missing:
        raise InfdbError(
            f"InfDB access is not configured: {', '.join(missing)} missing. Set them "
            f"in the environment or in {ENV_FILE} (see .env.example)."
        )
    if not values["INFDB_PORT"].isdecimal():
        raise InfdbError(f"INFDB_PORT must be a number, got {values['INFDB_PORT']!r}")
    return Settings(
        host=values["INFDB_HOST"],
        port=int(values["INFDB_PORT"]),
        database=values["INFDB_DB"],
        user=values["INFDB_USER"],
        password=values["INFDB_PASSWORD"],
        timeseries_schema=values.get("INFDB_TIMESERIES_SCHEMA") or RO_HEAT_SCHEMA,
    )


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse ``KEY=value`` lines; a value may be quoted, ``#`` starts a comment line."""
    values = {}
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            # The line itself may be a password, so only its number is reported.
            raise InfdbError(f"{path}, line {number}: expected KEY=value")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values
