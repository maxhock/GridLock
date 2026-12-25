"""The database export, against a real PostgreSQL server."""

import json
import time
from datetime import datetime

import pandas as pd
import psycopg
import pyarrow.parquet as pq
import pytest
from toys import SIMULATORS, battery, grid, home

import gridlock.cli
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


def test_only_completed_runs_export(url, tmp_path):
    with pytest.raises(RunError, match="is failed"):
        export_run(make_run(tmp_path / "homes_4", [1.0], status="failed"), url)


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
