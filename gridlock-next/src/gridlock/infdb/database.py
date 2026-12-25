"""Connecting to InfDB and checking that its schema is one we can read."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg

from gridlock.infdb.errors import InfdbError
from gridlock.infdb.settings import Settings

CONNECT_TIMEOUT_S = 10


@contextmanager
def connect(settings: Settings) -> Iterator[psycopg.Connection[Any]]:
    """Open a read-only session; database errors inside it become InfdbError."""
    where = f"InfDB '{settings.database}' at {settings.host}:{settings.port}"
    try:
        connection = psycopg.connect(
            host=settings.host,
            port=settings.port,
            dbname=settings.database,
            user=settings.user,
            password=settings.password,
            connect_timeout=CONNECT_TIMEOUT_S,
            application_name="gridlock",
        )
    except psycopg.Error as error:
        raise InfdbError(
            f"cannot connect to {where} as '{settings.user}': {error}"
        ) from error
    with connection:
        connection.read_only = True
        try:
            yield connection
        except psycopg.Error as error:
            raise InfdbError(f"query on {where} failed: {error}") from error


def require_columns(
    connection: psycopg.Connection[Any],
    schema: str,
    tables: Mapping[str, Sequence[str]],
    hint: str,
) -> None:
    """Raise one error naming every table and column that is missing or unreadable."""
    rows = connection.execute(
        "SELECT table_name, column_name FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name = ANY(%s)",
        (schema, list(tables)),
    ).fetchall()
    present = {tuple(row) for row in rows}
    existing = {table for table, _ in present}
    missing = []
    for table, columns in tables.items():
        absent = [column for column in columns if (table, column) not in present]
        if table not in existing:
            missing.append(f"table {schema}.{table}")
        elif absent:
            missing.append(f"{schema}.{table} column(s) {', '.join(absent)}")
    if missing:
        raise InfdbError(
            f"InfDB lacks, or this user may not read: {'; '.join(missing)}. {hint}"
        )
