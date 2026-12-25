import psycopg
import pytest

from gridlock.infdb import InfdbError, list_grids, settings
from gridlock.infdb.database import connect
from gridlock.infdb.settings import REQUIRED, load_settings


@pytest.fixture
def env_file(monkeypatch, tmp_path):
    for key in (*REQUIRED, "INFDB_TIMESERIES_SCHEMA"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    monkeypatch.setattr(settings, "ENV_FILE", path)
    return path


def test_env_file_is_read_and_the_environment_wins(env_file, monkeypatch):
    env_file.write_text(
        "# comment\n\nINFDB_HOST=file.example\nINFDB_PORT = 5433\nINFDB_DB=infdb\n"
        "INFDB_USER='reader'\nINFDB_PASSWORD=\"a=b#c\"\n"
    )
    monkeypatch.setenv("INFDB_HOST", "env.example")
    loaded = load_settings()
    assert loaded.identity == ("env.example", 5433, "infdb")
    assert (loaded.user, loaded.password) == ("reader", "a=b#c")
    assert loaded.timeseries_schema == "ro_heat"
    assert "a=b#c" not in repr(loaded)


def test_everything_missing_is_named_at_once(env_file):
    env_file.write_text("INFDB_HOST=db.example\nINFDB_USER=\n")
    message = "INFDB_PORT, INFDB_DB, INFDB_USER, INFDB_PASSWORD missing"
    with pytest.raises(InfdbError, match=message):
        load_settings()


def test_broken_env_line_is_located_without_showing_it(env_file):
    env_file.write_text("INFDB_HOST=db\nhunter2\n")
    with pytest.raises(InfdbError, match="line 2") as error:
        load_settings()
    assert "hunter2" not in str(error.value)


def test_unreachable_database_is_named(database, monkeypatch):
    monkeypatch.setenv("INFDB_DB", "nowhere")
    with pytest.raises(InfdbError, match="cannot connect to InfDB 'nowhere'"):
        list_grids(80331)


def test_session_cannot_write(database):
    with (
        pytest.raises(InfdbError, match="read-only") as error,
        connect(load_settings()) as connection,
    ):
        connection.execute("DELETE FROM pylovo.consumer_categories")
    assert isinstance(error.value.__cause__, psycopg.errors.ReadOnlySqlTransaction)
