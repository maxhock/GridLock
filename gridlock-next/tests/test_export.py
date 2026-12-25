"""The database export, against a real PostgreSQL server."""

import json
import os
import signal
import socket
import time
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import psycopg
import pyarrow.parquet as pq
import pytest
from toys import SIMULATORS, battery, grid, home

import gridlock.cli
import gridlock.export
from gridlock.errors import RunError
from gridlock.export import LiveExport, check_database, export_run


@pytest.fixture(scope="module")
def url(tmp_path_factory):
    try:
        import pixeltable_pgserver

        server = pixeltable_pgserver.get_server(
            tmp_path_factory.mktemp("pg"), cleanup_mode="stop"
        )
    except Exception as error:
        pytest.skip(f"cannot start an embedded PostgreSQL server: {error}")
    yield server.get_uri()
    server.cleanup()


def make_run(folder, values, status="completed"):
    folder.mkdir(exist_ok=True)
    record = {
        "name": "homes",
        "status": status,
        "started": "2026-01-01T10:00:00+01:00",
        "finished": "2026-01-01T10:01:00+01:00",
    }
    (folder / "run.json").write_text(json.dumps(record))
    (folder / "experiment.yaml").write_text("name: homes  # ä\n")
    times = pd.date_range("2023-01-15", periods=len(values), freq="15min", unit="us")
    pd.DataFrame(
        {"time": times, "instance": "lv", "quantity": "p_w", "value": values}
    ).to_parquet(folder / "results.parquet", index=False)
    return folder


def fetch(url, query):
    with psycopg.connect(url) as connection:
        return connection.execute(query).fetchall()


def test_runs_are_kept_apart_and_a_repeat_replaces(url, tmp_path):
    first = make_run(tmp_path / "homes_1", [1.0, 2.5])
    assert export_run(first, url) == 2
    assert export_run(make_run(tmp_path / "homes_2", [7.0]), url) == 1
    make_run(first, [1.0, 2.5, 0.1 + 0.2])
    assert export_run(first, url) == 3
    rows = fetch(url, "SELECT run, time, value FROM gridlock.result ORDER BY run, time")
    assert rows[0] == ("homes_1", datetime(2023, 1, 15), 1.0)
    assert [row[2] for row in rows] == [1.0, 2.5, 0.1 + 0.2, 7.0]
    runs = fetch(url, "SELECT run, experiment FROM gridlock.run ORDER BY run")
    assert runs == [
        ("homes_1", "name: homes  # ä\n"),
        ("homes_2", "name: homes  # ä\n"),
    ]


def test_a_failing_export_leaves_nothing_behind(url, tmp_path):
    run = make_run(tmp_path / "homes_3", [1.0, None])
    with pytest.raises(RunError, match=r"gridlock export .*homes_3"):
        export_run(run, url)
    assert not fetch(url, "SELECT 1 FROM gridlock.run WHERE run = 'homes_3'")


def test_a_run_that_is_going_on_does_not_export(url, tmp_path):
    with pytest.raises(RunError, match="is still running"):
        export_run(make_run(tmp_path / "homes_4", [1.0], status="running"), url)


@pytest.mark.parametrize("status", ["failed", "aborted"])
def test_a_broken_run_exports_what_it_has(url, tmp_path, status):
    folder = start_live(tmp_path / status)
    write_record(folder, status)
    assert export_run(folder, url) == 0  # it may have failed before any result
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.5\n1,lv,p_w,2.")
    append(folder, "step,instance,quantity,value\n1,home,p_w,3.0\n", "home-0")
    for _ in range(2):
        assert export_run(folder, url) == 2
        assert values_of(url, status) == [1.5, 3.0]
        assert status_of(url, status) == [(status,)]


def test_an_export_does_not_wait_for_a_run_that_is_writing(url, tmp_path):
    export_run(make_run(tmp_path / "homes_5", [1.0]), url)  # creates the tables
    with writing(url, "ROW EXCLUSIVE"):
        assert export_run(make_run(tmp_path / "homes_6", [1.0]), url) == 1


def test_an_export_does_not_mix_with_its_own_run(url, tmp_path):
    export_run(make_run(tmp_path / "other", [1.0]), url)  # creates the tables
    folder = start_live(tmp_path / "homes_7")
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.0\n")
    live = LiveExport(folder, url, interval_s=0.05)
    wait_for(lambda: values_of(url, "homes_7") == [1.0])
    append(folder, "1,lv,p_w,2.0\n")
    write_record(folder, "failed")
    with pytest.raises(RunError, match="still writing homes_7"):
        export_run(folder, url)
    live.finish()
    assert export_run(folder, url) == 2
    assert values_of(url, "homes_7") == [1.0, 2.0]


@contextmanager
def writing(url, mode):
    """Hold a lock on the results, as another session at work does."""
    with psycopg.connect(url) as other:
        # Without this a regression would hang the tests instead of failing one.
        other.execute("SET idle_in_transaction_session_timeout = '10s'")
        other.execute(f"LOCK TABLE gridlock.result IN {mode} MODE")
        yield
        other.rollback()


def test_unreachable_database_is_reported():
    with pytest.raises(RunError, match="Cannot reach the results database"):
        check_database("postgresql://nobody@127.0.0.1:1/none")


def start_live(folder):
    """A run in progress: `run.json` says running and nothing is recorded yet."""
    (folder / "results").mkdir(parents=True)
    write_record(folder, "running")
    (folder / "experiment.yaml").write_text("name: homes\n")
    return folder


def write_record(folder, status):
    record = {
        "name": "homes",
        "status": status,
        "started": "2026-01-01T10:00:00+01:00",
        "clock": {"start": "2023-01-15T00:00:00", "step_s": 900.0, "steps": 3},
    }
    (folder / "run.json").write_text(json.dumps(record))


def append(folder, text, process="lv-0"):
    with (folder / "results" / f"{process}.csv").open("a") as handle:
        handle.write(text)


def wait_for(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def values_of(url, run):
    query = f"SELECT value FROM gridlock.result WHERE run = '{run}' ORDER BY time"
    return [value for (value,) in fetch(url, query)]


def status_of(url, run):
    return fetch(url, f"SELECT status FROM gridlock.run WHERE run = '{run}'")


def test_rows_arrive_while_the_run_is_going(url, tmp_path):
    export_run(make_run(tmp_path / "other", [1.0]), url)  # creates the tables
    folder = start_live(tmp_path / "live_1")
    live = LiveExport(folder, url, interval_s=0.02)
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.5\n1,lv,p_w,2.")
    wait_for(lambda: values_of(url, "live_1") == [1.5])
    assert status_of(url, "live_1") == [("running",)]
    append(folder, "25\n")
    wait_for(lambda: values_of(url, "live_1") == [1.5, 2.25])
    append(folder, "2,lv,p_w,-3.0\n")
    write_record(folder, "failed")
    live.finish()
    assert values_of(url, "live_1") == [1.5, 2.25, -3.0]
    assert status_of(url, "live_1") == [("failed",)]


def test_a_lost_connection_neither_loses_nor_doubles_rows(url, tmp_path):
    export_run(make_run(tmp_path / "other", [1.0]), url)
    folder = start_live(tmp_path / "live_2")
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.0\n")
    live = LiveExport(folder, url, interval_s=0.02)
    wait_for(lambda: values_of(url, "live_2") == [1.0])
    fetch(
        url,
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE pid <> pg_backend_pid() AND backend_type = 'client backend'",
    )
    append(folder, "1,lv,p_w,2.0\n")
    wait_for(lambda: values_of(url, "live_2") == [1.0, 2.0])
    live.finish()
    assert values_of(url, "live_2") == [1.0, 2.0]


@pytest.mark.parametrize("status", ["completed", "failed", "aborted"])
def test_a_connection_lost_at_the_end_is_replaced(url, tmp_path, status):
    folder = start_live(tmp_path / f"live_end_{status}")
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.0\n")
    live = LiveExport(folder, url, interval_s=0.02)
    wait_for(lambda: values_of(url, folder.name) == [1.0])
    # Nothing is sent until `finish`, so only that can notice the lost connection.
    live._sync, sync = lambda: None, live._sync
    time.sleep(0.1)
    fetch(url, f"SELECT pg_terminate_backend({backend(live)})")
    append(folder, "1,lv,p_w,2.0\n")
    write_record(folder, status)
    live._sync = sync
    live.finish()
    assert values_of(url, folder.name) == [1.0, 2.0]
    assert status_of(url, folder.name) == [(status,)]


def backend(live):
    return live._connection.info.backend_pid


def test_a_server_that_never_answers_does_not_hold_up_the_end(tmp_path):
    folder = start_live(tmp_path / "live_4")
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"postgresql://nobody@127.0.0.1:{silent.getsockname()[1]}/none"
        live = LiveExport(folder, url, interval_s=0.02, patience_s=0.3)
        write_record(folder, "completed")
        with pytest.raises(RunError, match=r"no progress .*gridlock export .*live_4"):
            live.finish()


def test_a_frozen_server_does_not_hold_up_the_end(url, tmp_path):
    folder = start_live(tmp_path / "live_5")
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.0\n")
    live = LiveExport(folder, url, interval_s=0.02, patience_s=0.3)
    wait_for(lambda: values_of(url, "live_5") == [1.0])
    frozen = backend(live)
    os.kill(frozen, signal.SIGSTOP)
    try:
        append(folder, "1,lv,p_w,2.0\n")
        write_record(folder, "completed")
        with pytest.raises(RunError, match="no progress"):
            live.finish()
    finally:
        os.kill(frozen, signal.SIGCONT)
    live.finish()
    assert values_of(url, "live_5") == [1.0, 2.0]
    assert status_of(url, "live_5") == [("completed",)]


def test_a_locked_table_does_not_hold_up_the_end(url, tmp_path):
    folder = start_live(tmp_path / "live_6")
    live = LiveExport(folder, url, interval_s=0.02, patience_s=0.3)
    wait_for(lambda: status_of(url, "live_6"))
    with writing(url, "ACCESS EXCLUSIVE"):
        append(folder, "step,instance,quantity,value\n0,lv,p_w,1.0\n")
        write_record(folder, "completed")
        with pytest.raises(RunError, match="no progress"):
            live.finish()
        # The rows are missing, so the database must not call the run complete.
        assert status_of(url, "live_6") == [("running",)]
    live.finish()
    assert values_of(url, "live_6") == [1.0]


def test_a_slow_database_that_gets_on_is_waited_for(url, tmp_path, monkeypatch):
    folder = start_live(tmp_path / "live_7")
    line = "0,lv,p_w,1.0\n"
    monkeypatch.setattr(gridlock.export, "_CHUNK_BYTES", len(line))
    copy = gridlock.export._copy
    monkeypatch.setattr(
        gridlock.export, "_copy", lambda *rows: time.sleep(0.1) or copy(*rows)
    )
    append(folder, line * 10)
    write_record(folder, "completed")
    LiveExport(folder, url, patience_s=0.5).finish()
    assert values_of(url, "live_7") == [1.0] * 10


def test_a_line_nobody_can_read_is_reported(url, tmp_path):
    folder = start_live(tmp_path / "live_8")
    live = LiveExport(folder, url, interval_s=0.02)
    append(folder, "Welcome to sim1\n")
    time.sleep(0.1)
    write_record(folder, "failed")
    with pytest.raises(RunError, match="misses the end"):
        live.finish()
    with pytest.raises(RunError, match=r"Exporting .* failed"):
        export_run(folder, url)


def test_an_absent_database_does_not_disturb_the_run(tmp_path):
    folder = start_live(tmp_path / "live_3")
    live = LiveExport(folder, "postgresql://nobody@127.0.0.1:1/none", interval_s=0.02)
    append(folder, "step,instance,quantity,value\n0,lv,p_w,1.0\n")
    time.sleep(0.1)
    write_record(folder, "failed")
    with pytest.raises(RunError, match="misses the end"):
        live.finish()


@pytest.fixture
def command(url, workshop, monkeypatch):
    monkeypatch.setattr(gridlock.cli, "SIMULATORS", SIMULATORS)
    monkeypatch.setattr(gridlock.cli, "Environments", lambda: workshop.python_for)
    monkeypatch.setenv("GRIDLOCK_DATABASE_URL", url)
    runs = workshop.folder / "runs"

    def call(name, *arguments):
        extra = ["--runs-dir", str(runs)] if name == "run" else []
        code = gridlock.cli.main([name, *map(str, arguments), *extra])
        return code, sorted(runs.iterdir()) if runs.exists() else []

    return call


def stored(url, run):
    columns = "time, instance, quantity, value"
    query = f"SELECT {columns} FROM gridlock.result WHERE run = '{run}'"
    return sorted(fetch(url, query))


def test_a_run_ends_up_in_the_database(url, command, workshop):
    code, (run,) = command("run", workshop.write(grid(home(battery(), placement=1))))
    assert code == 0
    table = pq.ParquetFile(run / "results.parquet").read().to_pylist()
    assert stored(url, run.name) == sorted(tuple(row.values()) for row in table)
    assert status_of(url, run.name) == [("completed",)]
    before = stored(url, run.name)
    assert command("export", run)[0] == 0
    assert stored(url, run.name) == before


def test_a_failed_run_keeps_its_rows_and_its_own_error(url, command, workshop, capsys):
    bomb = {"id": "b", "type": "toy-bomb", "config": {"how": "raise"}, "placement": 3}
    code, (run,) = command("run", workshop.write(grid(home(placement=1), bomb)))
    assert code == 1
    assert "the fuse blew" in capsys.readouterr().err
    assert status_of(url, run.name) == [("failed",)]
    assert {row[0].hour for row in stored(url, run.name)} == {0}


def test_nobody_reading_the_output_does_not_stop_the_export(
    url, command, workshop, monkeypatch
):
    class Closed:
        """A pipe whose reader is gone; writing fails at once."""

        def write(self, text):
            raise BrokenPipeError

        def isatty(self):
            return False

        def flush(self):
            pass

        def fileno(self):
            return spare

    spare = os.open(os.devnull, os.O_WRONLY)
    monkeypatch.setattr("sys.stdout", Closed())
    code, (run,) = command("run", workshop.write(grid(home(placement=1))))
    os.close(spare)
    assert code == 0
    assert status_of(url, run.name) == [("completed",)]


def test_the_summary_is_shown_even_if_the_export_fails(
    command, workshop, monkeypatch, capsys
):
    def fail(_):
        raise RunError("the database is gone")

    monkeypatch.setattr(LiveExport, "finish", fail)
    assert command("run", workshop.write(grid(home(placement=1))))[0] == 1
    output = capsys.readouterr()
    assert "highest voltage" in output.out
    assert "Results are in" in output.out
    assert "the database is gone" in output.err


def test_an_unreachable_database_stops_a_run_before_it_starts(
    command, workshop, monkeypatch, capsys
):
    monkeypatch.setenv("GRIDLOCK_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    assert command("run", workshop.write(grid(home(placement=1)))) == (1, [])
    assert "Cannot reach the results database" in capsys.readouterr().err


def test_export_without_a_database_says_what_to_set(
    command, workshop, monkeypatch, capsys
):
    monkeypatch.setenv("GRIDLOCK_DATABASE_URL", "")
    assert command("export", workshop.folder)[0] == 1
    assert "set GRIDLOCK_DATABASE_URL" in capsys.readouterr().err
