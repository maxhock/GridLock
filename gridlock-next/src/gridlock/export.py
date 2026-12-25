"""Runs in PostgreSQL, live and afterwards, for SQL across runs and dashboards.

Only the core talks to the database, never a simulator: `LiveExport` follows the
result files from a thread of its own, so a slow or absent database costs a run
neither time nor results.
"""

import csv
import json
import logging
import threading
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import pyarrow.parquet as pq

from gridlock.clock import Clock
from gridlock.env_file import read_env
from gridlock.errors import RunError
from gridlock.results import RESULTS, RUN_FILE

log = logging.getLogger(__name__)

DATABASE_URL = "GRIDLOCK_DATABASE_URL"

# `time` has no zone because the simulated clock has none.
_TABLES = """
CREATE SCHEMA IF NOT EXISTS gridlock;
CREATE TABLE IF NOT EXISTS gridlock.run (
    run text PRIMARY KEY,
    name text NOT NULL,
    status text NOT NULL,
    started timestamptz NOT NULL,
    finished timestamptz,
    record jsonb NOT NULL,
    experiment text NOT NULL
);
CREATE TABLE IF NOT EXISTS gridlock.result (
    run text NOT NULL,
    time timestamp NOT NULL,
    instance text NOT NULL,
    quantity text NOT NULL,
    value double precision NOT NULL
);
CREATE INDEX IF NOT EXISTS result_lookup
    ON gridlock.result (run, quantity, instance, time);
"""
_HYPERTABLE = """
SELECT create_hypertable('gridlock.result', 'time', if_not_exists => true)
"""
# Serialises writers: concurrent CREATE ... IF NOT EXISTS can fail in PostgreSQL,
# and two exports of one run would both find nothing to replace.
_LOCK = "SELECT pg_advisory_xact_lock(hashtext('gridlock.export'))"
_CONNECT_TIMEOUT_S = 10
# Bounds how long a database that stops answering can hold up the end of a run.
_LIVE_OPTIONS = {
    "options": "-c statement_timeout=30s -c lock_timeout=30s",
    "tcp_user_timeout": 30_000,
}
_LIVE_INTERVAL_S = 2.0
_LIVE_CHUNK_BYTES = 8_000_000

Row = tuple[Any, str, str, float]


def database_url() -> str | None:
    """Return where results go, None if there is no results database."""
    try:
        return read_env("GRIDLOCK_").get(DATABASE_URL) or None
    except ValueError as error:
        raise RunError(str(error)) from error


def check_database(url: str) -> None:
    """Fail now rather than after a long run if the database is unreachable."""
    try:
        psycopg.connect(url, connect_timeout=_CONNECT_TIMEOUT_S).close()
    except psycopg.Error as error:
        raise RunError(f"Cannot reach the results database: {error}") from error


def export_run(run_dir: Path, url: str) -> int:
    """Write a completed run in one transaction; return the number of rows.

    A run that is already there is replaced, so an export can be repeated.
    """
    run_dir = run_dir.resolve()
    record = _read_record(run_dir)
    if record["status"] != "completed":
        raise RunError(f"{run_dir} is {record['status']}; only completed runs export")
    rows = 0
    try:
        with psycopg.connect(url, connect_timeout=_CONNECT_TIMEOUT_S) as connection:
            _create_tables(connection)
            _write_record(connection, run_dir, record)
            _delete_results(connection, run_dir.name)
            for batch in pq.ParquetFile(run_dir / RESULTS).iter_batches(
                columns=["time", "instance", "quantity", "value"]
            ):
                columns = (column.to_pylist() for column in batch)
                _copy(connection, run_dir.name, zip(*columns, strict=True))
                rows += len(batch)
    except psycopg.Error as error:
        raise RunError(
            f"Exporting {run_dir} failed: {error}. Its files are complete; "
            f"repeat with: gridlock export {run_dir}"
        ) from error
    return rows


class LiveExport:
    """Follows a run's result files and keeps the database up to date.

    Problems with the database are logged and retried, never raised, until
    `finish`. A new connection starts the run's rows from scratch: after a lost
    connection nobody can tell whether the last commit was made.
    """

    def __init__(
        self, run_dir: Path, url: str, interval_s: float = _LIVE_INTERVAL_S
    ) -> None:
        """Start following a run whose `run.json` has been written."""
        self._run_dir = run_dir.resolve()
        self._url = url
        self._interval_s = interval_s
        self._connection: psycopg.Connection | None = None
        self._offsets: dict[Path, int] = {}
        self._reported = False
        clock = _read_record(self._run_dir)["clock"]
        self._clock = Clock(
            datetime.fromisoformat(clock["start"]), clock["step_s"], clock["steps"]
        )
        self._stop = threading.Event()
        # A daemon, so that a hanging database cannot keep the program alive.
        self._thread = threading.Thread(
            target=self._follow, name="live-export", daemon=True
        )
        self._thread.start()

    def finish(self) -> None:
        """Send the rest and the final status; call once `run.json` has it.

        Raises RunError if the database does not hold the complete run afterwards.
        """
        self._stop.set()
        self._thread.join()
        try:
            self._sync()
        except psycopg.Error as error:
            self._disconnect()
            if _read_record(self._run_dir)["status"] == "completed":
                log.warning("Live export was interrupted; exporting the whole run")
                export_run(self._run_dir, self._url)
            else:
                raise RunError(
                    f"The results database misses the end of {self._run_dir}: {error}"
                ) from error
        self._disconnect()

    def _follow(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                self._sync()
            except psycopg.Error as error:
                self._disconnect()
                if not self._reported:
                    log.warning("Live export paused, will retry: %s", error)
                self._reported = True
            else:
                if self._reported:
                    log.warning("Live export resumed")
                self._reported = False

    def _sync(self) -> None:
        """Send every complete line that is not in the database yet."""
        if self._connection is None:
            self._connect()
        assert self._connection is not None
        with self._connection.transaction():
            _write_record(self._connection, self._run_dir, _read_record(self._run_dir))
        for path in sorted((self._run_dir / "results").glob("*.csv")):
            while chunk := self._read_new(path):
                with self._connection.transaction():
                    _copy(self._connection, self._run_dir.name, self._rows(chunk))
                self._offsets[path] = self._offsets.get(path, 0) + len(chunk)

    def _connect(self) -> None:
        connection = psycopg.connect(
            self._url,
            connect_timeout=_CONNECT_TIMEOUT_S,
            autocommit=True,
            **_LIVE_OPTIONS,  # type: ignore[arg-type]
        )
        try:
            with connection.transaction():
                _create_tables(connection)
                _delete_results(connection, self._run_dir.name)
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        self._offsets = {}

    def _disconnect(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _read_new(self, path: Path) -> bytes:
        """Return unsent whole lines; a process may be in the middle of one."""
        with path.open("rb") as handle:
            handle.seek(self._offsets.get(path, 0))
            chunk = handle.read(_LIVE_CHUNK_BYTES)
        return chunk[: chunk.rfind(b"\n") + 1]

    def _rows(self, chunk: bytes) -> Iterable[Row]:
        for step, instance, quantity, value in csv.reader(
            chunk.decode("utf-8").splitlines()
        ):
            if step != "step":
                yield self._clock.time(int(step)), instance, quantity, float(value)


def _read_record(run_dir: Path) -> dict[str, Any]:
    path = run_dir / RUN_FILE
    if not path.is_file():
        raise RunError(f"{run_dir} is not a run directory (no {RUN_FILE})")
    return json.loads(path.read_text(encoding="utf-8"))


def _create_tables(connection: psycopg.Connection) -> None:
    connection.execute(_LOCK)
    existing = connection.execute("SELECT to_regclass('gridlock.result')").fetchone()
    connection.execute(_TABLES)
    if existing == (None,) and _has_timescale(connection):
        connection.execute(_HYPERTABLE)


def _has_timescale(connection: psycopg.Connection) -> bool:
    query = "SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"
    return connection.execute(query).fetchone() is not None


def _write_record(
    connection: psycopg.Connection, run_dir: Path, record: dict[str, Any]
) -> None:
    connection.execute(
        "INSERT INTO gridlock.run VALUES (%s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (run) DO UPDATE SET (name, status, started, finished, record, "
        "experiment) = ROW (excluded.name, excluded.status, excluded.started, "
        "excluded.finished, excluded.record, excluded.experiment)",
        (
            *(run_dir.name, record["name"], record["status"]),
            *(record["started"], record.get("finished"), json.dumps(record)),
            (run_dir / "experiment.yaml").read_text(encoding="utf-8"),
        ),
    )


def _delete_results(connection: psycopg.Connection, run: str) -> None:
    connection.execute("DELETE FROM gridlock.result WHERE run = %s", (run,))


def _copy(connection: psycopg.Connection, run: str, rows: Iterable[Row]) -> None:
    statement = "COPY gridlock.result (run, time, instance, quantity, value) FROM STDIN"
    with connection.cursor() as cursor, cursor.copy(statement) as copy:
        for row in rows:
            copy.write_row((run, *row))
