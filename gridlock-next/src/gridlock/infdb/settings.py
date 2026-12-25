"""Where InfDB is and who we are: environment variables or the ``.env`` file."""

from dataclasses import dataclass, field

from gridlock.env_file import ENV_FILE, read_env
from gridlock.infdb.errors import InfdbError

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
    try:
        values = read_env("INFDB_", ENV_FILE)
    except ValueError as error:
        raise InfdbError(str(error)) from error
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
