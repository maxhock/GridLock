"""Runs in PostgreSQL, live and afterwards, for SQL across runs and dashboards.

Only the core talks to the database, never a simulator: `LiveExport` follows the
result files from a thread of its own, so a slow or absent database costs a run
neither time nor results.
"""

import csv
import json
import logging
import threading
import time
from collections.abc import Iterable, Iterator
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
_EXISTING = (
    "SELECT to_regclass('gridlock.result'), to_regclass('gridlock.result_lookup')"
)
# Concurrent CREATE ... IF NOT EXISTS can fail in PostgreSQL.
_CREATION_LOCK = "SELECT pg_advisory_xact_lock(hashtext('gridlock.export'))"
# One connection owns the rows of a run at a time and keeps the lock until it ends: two
# that take turns would both add them. A connection we have given up still owns them
# while the server is working for it, and could commit after its successor.
_RUN_LOCK = "SELECT pg_advisory_lock(hashtext('gridlock.export'), hashtext(%s))"
# Longer than a server needs to notice that the run which just ended has hung up.
_RUN_LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"
_CONNECT_TIMEOUT_S = 10
# Ends waiting for locks and for a lost network. A server that freezes while its host
# still answers is noticed by nothing but `_PATIENCE_S`. The keepalives make the server
# notice a lost client, or it would keep the run's lock for two hours.
_LIVE_OPTIONS = {
    "options": "-c statement_timeout=30s -c lock_timeout=30s -c tcp_keepalives_idle=10"
    " -c tcp_keepalives_interval=5 -c tcp_keepalives_count=3",
    "tcp_user_timeout": 30_000,
}
_LIVE_INTERVAL_S = 2.0
_CHUNK_BYTES = 8_000_000
# How long the end of a run waits for a database that takes nothing any more. Not a
# limit on the whole, which would cut off a large backlog that is getting through.
_PATIENCE_S = 60.0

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
    """Write a run that has ended, in one transaction; return the number of rows.

    A run that is already there is replaced, so an export can be repeated. Of a failed
    or aborted run there is what its processes had sent.
    """
    run_dir = run_dir.resolve()
    record = _read_record(run_dir)
    if record["status"] == "running":
        raise RunError(
            f"{run_dir} is still running according to its {RUN_FILE}; "
            "export it when it has ended"
        )
    try:
        with psycopg.connect(url, connect_timeout=_CONNECT_TIMEOUT_S) as connection:
            _own(connection, run_dir)
            _create_tables(connection)
            _write_record(connection, run_dir, record)
            _delete_results(connection, run_dir.name)
            return sum(
                _copy(connection, run_dir.name, rows)
                for rows in _finished_rows(run_dir, record)
            )
    except (psycopg.Error, ValueError) as error:
        raise RunError(
            f"Exporting {run_dir} failed: {error}. Its files are untouched; "
            f"repeat with: gridlock export {run_dir}"
        ) from error


class LiveExport:
    """Follows a run's result files and keeps the database up to date.

    Problems with the database are logged and retried, never raised, until
    `finish`. A new connection starts the run's rows from scratch: after a lost
    connection nobody can tell whether the last commit was made.

    Only the thread touches the connection, so that nothing the database does can hold
    up the run for longer than `finish` is willing to wait.
    """

    def __init__(
        self,
        run_dir: Path,
        url: str,
        interval_s: float = _LIVE_INTERVAL_S,
        patience_s: float = _PATIENCE_S,
    ) -> None:
        """Start following a run whose `run.json` has been written."""
        self._run_dir = run_dir.resolve()
        self._url = url
        self._interval_s = interval_s
        self._patience_s = patience_s
        self._last_progress = time.monotonic()
        self._connection: psycopg.Connection | None = None
        self._offsets: dict[Path, int] = {}
        self._error: Exception | None = None
        """What the last attempt to send something ended with."""
        self._clock = _read_clock(_read_record(self._run_dir))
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
        self._last_progress = time.monotonic()
        self._stop.set()
        while self._thread.is_alive():
            left = self._last_progress + self._patience_s - time.monotonic()
            if left <= 0:
                raise self._incomplete(f"no progress for {self._patience_s:g} s")
            try:
                self._thread.join(left)
            except KeyboardInterrupt:
                log.warning("%s", self._incomplete("interrupted"))
                raise
        if self._error:
            raise self._incomplete(self._error) from self._error

    def _incomplete(self, reason: object) -> RunError:
        return RunError(
            f"The results database misses the end of {self._run_dir}: {reason}. "
            f"The files are untouched; repeat with: gridlock export {self._run_dir}"
        )

    def _follow(self) -> None:
        while not self._stop.wait(self._interval_s):
            failed_before = self._error is not None
            self._try_sync()
            if self._error and not failed_before:
                log.warning("Live export paused, will retry: %s", self._error)
            elif failed_before and not self._error:
                log.warning("Live export resumed")
        self._try_sync()
        if self._error:
            # The connection may have died unnoticed since the last time it was used.
            self._try_sync()
        self._disconnect()

    def _try_sync(self) -> None:
        try:
            self._sync()
        except Exception as error:
            # Whatever it is: raised here it would end the thread, and nobody knew.
            self._disconnect()
            self._error = error
        else:
            self._error = None

    def _sync(self) -> None:
        """Send every complete line that is not in the database yet."""
        # Read before the rows and written after them: a run that the database calls
        # completed has all its rows.
        record = _read_record(self._run_dir)
        connection = self._connection or self._connect()
        for path in _result_files(self._run_dir):
            for chunk in _whole_lines(path, self._offsets.get(path, 0)):
                with connection.transaction():
                    _copy(connection, self._run_dir.name, _parse(chunk, self._clock))
                self._offsets[path] = self._offsets.get(path, 0) + len(chunk)
                self._last_progress = time.monotonic()
        with connection.transaction():
            _write_record(connection, self._run_dir, record)
        self._last_progress = time.monotonic()

    def _connect(self) -> psycopg.Connection:
        connection = psycopg.connect(
            self._url,
            connect_timeout=_CONNECT_TIMEOUT_S,
            autocommit=True,
            **_LIVE_OPTIONS,  # type: ignore[arg-type]
        )
        try:
            _own(connection, self._run_dir)
            _create_tables(connection)
            unfinished = _read_record(self._run_dir) | {"status": "running"}
            with connection.transaction():
                _write_record(connection, self._run_dir, unfinished)
                _delete_results(connection, self._run_dir.name)
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        self._offsets = {}
        self._last_progress = time.monotonic()
        return connection

    def _disconnect(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None


def _result_files(run_dir: Path) -> list[Path]:
    return sorted((run_dir / "results").glob("*.csv"))


def _whole_lines(path: Path, offset: int = 0) -> Iterator[bytes]:
    """Yield a file in chunks of whole lines; its writer may be in the middle of one."""
    with path.open("rb") as handle:
        while True:
            handle.seek(offset)
            chunk = handle.read(_CHUNK_BYTES)
            lines = chunk[: chunk.rfind(b"\n") + 1]
            if not lines:
                return
            yield lines
            offset += len(lines)


def _parse(lines: bytes, clock: Clock) -> Iterator[Row]:
    for step, instance, quantity, value in csv.reader(
        lines.decode("utf-8").splitlines()
    ):
        if step != "step":
            yield clock.time(int(step)), instance, quantity, float(value)


def _finished_rows(run_dir: Path, record: dict[str, Any]) -> Iterator[Iterable[Row]]:
    """Yield the rows of a run that has ended, in batches."""
    if record["status"] == "completed":
        for batch in pq.ParquetFile(run_dir / RESULTS).iter_batches(
            columns=["time", "instance", "quantity", "value"]
        ):
            yield zip(*(column.to_pylist() for column in batch), strict=True)
        return
    # Only a completed run has its results merged.
    clock = _read_clock(record)
    for path in _result_files(run_dir):
        for lines in _whole_lines(path):
            yield _parse(lines, clock)


def _read_record(run_dir: Path) -> dict[str, Any]:
    path = run_dir / RUN_FILE
    if not path.is_file():
        raise RunError(f"{run_dir} is not a run directory (no {RUN_FILE})")
    return json.loads(path.read_text(encoding="utf-8"))


def _read_clock(record: dict[str, Any]) -> Clock:
    clock = record["clock"]
    start = datetime.fromisoformat(clock["start"])
    return Clock(start, clock["step_s"], clock["steps"])


def _create_tables(connection: psycopg.Connection) -> None:
    """Create what is missing, in a transaction of its own.

    Nothing is executed for what exists: even then CREATE INDEX IF NOT EXISTS waits for
    everybody who is writing results.
    """
    with connection.transaction():
        if None not in _existing(connection):
            return
        connection.execute(_CREATION_LOCK)
        # Asked again, as another run may have created them in the meantime.
        table, _ = _existing(connection)
        connection.execute(_TABLES)
        if table is None and _has_timescale(connection):
            connection.execute(_HYPERTABLE)


def _existing(connection: psycopg.Connection) -> tuple[str | None, str | None]:
    """Return the names of the result table and its index, None for a missing one."""
    row = connection.execute(_EXISTING).fetchone()
    assert row is not None
    return row[0], row[1]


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


def _own(connection: psycopg.Connection, run_dir: Path) -> None:
    """Become the only one to write a run, for as long as the connection lasts."""
    try:
        with connection.transaction():
            connection.execute(_RUN_LOCK_TIMEOUT)
            connection.execute(_RUN_LOCK, (run_dir.name,))
    except psycopg.errors.LockNotAvailable as error:
        raise RunError(
            f"Another connection is still writing {run_dir.name} into the results "
            "database, probably its own `gridlock run`; export it when that has ended"
        ) from error


def _delete_results(connection: psycopg.Connection, run: str) -> None:
    connection.execute("DELETE FROM gridlock.result WHERE run = %s", (run,))


def _copy(connection: psycopg.Connection, run: str, rows: Iterable[Row]) -> int:
    """Add rows of a run; return their number."""
    statement = "COPY gridlock.result (run, time, instance, quantity, value) FROM STDIN"
    with connection.cursor() as cursor, cursor.copy(statement) as copy:
        count = 0
        for row in rows:
            copy.write_row((run, *row))
            count += 1
    return count
