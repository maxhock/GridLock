"""A real PostgreSQL server holding a small InfDB."""

import json
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from gridlock.infdb import LoadInfo, settings

SCHEMA = Path(__file__).with_name("schema.sql")
NET = {"_module": "pandapower.auxiliary", "_class": "pandapowerNet", "_object": {}}

# Two versions of postcode 80331; only the newer one has grid (2, -1).
# Vertex 12 of grid (1, 1) holds a house with a shop and a single-family home.
# Vertex 15 holds an office block for a public body and a home whose business part
# is supplied from the MV grid. Street-side connection points differ on purpose.
CONTENT = """
INSERT INTO pylovo.version (version_id, created_at, generation_parameters) VALUES
    ('9', '2025-01-01', NULL),
    ('10', '2026-01-01',
     '{"load_calculation": {"nonresidential_load_model": "building_use"}}');
INSERT INTO pylovo.grid_result
    (grid_result_id, version_id, plz, kcid, bcid, transformer_rated_power) VALUES
    (1, '9', 80331, 1, 1, 250), (2, '10', 80331, 1, 1, 400),
    (3, '10', 80331, 2, -1, 630);
INSERT INTO pylovo.consumer_categories VALUES
    (1, 'Commercial', NULL, NULL, 79, 245.7, 0.5),
    (2, 'Public', NULL, NULL, 29, 155.7, 0.6),
    (3, 'Residential', 16.825, 3000, NULL, NULL, 0.07);
INSERT INTO pylovo.buildings_result
    (version_id, grid_result_id, objectid, vertice_id, connection_point, households,
     residential_floor_area, nonresidential_floor_area, nonresidential_use,
     residential_peak_load_in_kw, nonresidential_peak_load_in_kw,
     nonresidential_mv_direct, load_class) VALUES
    ('10', 2, 'shop',   12, 15, 2, 300, 100,  'Commercial', 33.6, 7.9, false, 'retail'),
    ('10', 2, 'home',   12, 15, 1, 150, 0,    NULL,         16.8, 0,   false, NULL),
    ('10', 2, 'office', 15, 12, 1, 0,   500,  'Public',     0,    14,  false, NULL),
    ('10', 2, 'works',  15, 12, 1, 100, 3900, 'Commercial', 16.8, 308, true,  NULL);
"""


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    # pgserver runs PostgreSQL as a user of its own when the tests run as root.
    try:
        import pixeltable_pgserver

        instance = pixeltable_pgserver.get_server(
            tmp_path_factory.mktemp("pg"), cleanup_mode="stop"
        )
    except Exception as error:
        pytest.skip(f"cannot start an embedded PostgreSQL server: {error}")
    yield conninfo_to_dict(instance.get_uri())
    instance.cleanup()


@pytest.fixture
def database(server, monkeypatch, tmp_path):
    """A fresh InfDB with the environment pointing at it; yields a writing session."""
    with psycopg.connect(**server, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS infdb WITH (FORCE)")
        admin.execute("CREATE DATABASE infdb")
    monkeypatch.setattr(settings, "ENV_FILE", tmp_path / "absent.env")
    monkeypatch.setenv("INFDB_HOST", server["host"])
    monkeypatch.setenv("INFDB_PORT", server.get("port") or "5432")
    monkeypatch.setenv("INFDB_DB", "infdb")
    monkeypatch.setenv("INFDB_USER", server["user"])
    monkeypatch.setenv("INFDB_PASSWORD", "unused")
    monkeypatch.delenv("INFDB_TIMESERIES_SCHEMA", raising=False)
    with psycopg.connect(**(server | {"dbname": "infdb"}), autocommit=True) as session:
        session.execute(SCHEMA.read_text())
        session.execute(CONTENT)
        for grid_result_id in (1, 2, 3):
            net = NET | {"_object": {"name": f"net {grid_result_id}"}}
            session.execute(
                "UPDATE pylovo.grid_result SET grid = %s WHERE grid_result_id = %s",
                (json.dumps(net), grid_result_id),
            )
        yield session


@pytest.fixture
def offline(monkeypatch):
    """Call it to make the database unreachable, keeping its identity."""

    def refuse(*args, **kwargs):
        raise psycopg.OperationalError("server is down")

    return lambda: monkeypatch.setattr(psycopg, "connect", refuse)


def load(vertex, category):
    # pandapower returns the vertex as a float.
    attributes = {"consumer_vertex": float(vertex), "category": category}
    return LoadInfo(7, 0.4, f"Load {vertex} {category}", attributes)


@pytest.fixture
def loads():
    return {
        0: load(12, "Residential"),
        1: load(12, "Commercial"),
        2: load(15, "Public"),
        3: load(15, "Residential"),
    }
