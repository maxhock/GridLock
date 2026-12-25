import json
import logging

import pytest

from gridlock.infdb import GridQuery, InfdbError, fetch_grids, list_grids


def net_name(grid):
    return json.loads(grid.path.read_text())["_object"]["name"]


def test_postcode_yields_every_grid_of_the_newest_version(database, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    grids = fetch_grids([GridQuery(80331)], tmp_path)
    assert [grid.name for grid in grids] == ["80331_1_1", "80331_2_-1"]
    assert {grid.version for grid in grids} == {"10"}
    assert [net_name(grid) for grid in grids] == ["net 2", "net 3"]
    assert "using version '10'" in caplog.text


def test_queries_keep_their_order_and_version(database, tmp_path):
    queries = [GridQuery(80331, 2, -1), GridQuery(80331, 1, 1, version="9")]
    grids = fetch_grids(queries, tmp_path)
    assert [net_name(grid) for grid in grids] == ["net 3", "net 1"]


def test_pinned_queries_are_answered_offline(database, tmp_path, offline):
    queries = [GridQuery(80331, version="10"), GridQuery(80331, 1, 1, "9")]
    online = fetch_grids(queries, tmp_path)
    offline()
    assert fetch_grids(queries, tmp_path) == online


def test_one_cached_grid_does_not_stand_for_its_postcode(database, tmp_path, offline):
    fetch_grids([GridQuery(80331, 1, 1, "10")], tmp_path)
    offline()
    with pytest.raises(InfdbError, match="server is down"):
        fetch_grids([GridQuery(80331, version="10")], tmp_path)


def test_unpinned_query_never_reuses_an_outdated_version(database, tmp_path, offline):
    fetch_grids([GridQuery(80331, 1, 1)], tmp_path)
    database.execute(
        "INSERT INTO pylovo.version VALUES ('11', NULL, '2026-06-01');"
        "INSERT INTO pylovo.grid_result (grid_result_id, version_id, plz, kcid, bcid,"
        """ grid) VALUES (4, '11', 80331, 1, 1, '{"_class": "pandapowerNet"}')"""
    )
    assert fetch_grids([GridQuery(80331, 1, 1)], tmp_path)[0].version == "11"
    offline()
    with pytest.raises(InfdbError, match="server is down"):
        fetch_grids([GridQuery(80331, 1, 1)], tmp_path)


def test_other_database_has_its_own_cache(database, tmp_path, offline, monkeypatch):
    fetch_grids([GridQuery(80331, 1, 1, "10")], tmp_path)
    offline()
    monkeypatch.setenv("INFDB_DB", "another")
    with pytest.raises(InfdbError, match="server is down"):
        fetch_grids([GridQuery(80331, 1, 1, "10")], tmp_path)


@pytest.mark.parametrize(
    ("query", "message"),
    [
        (GridQuery(12345), "no pylovo grids for postcode 12345"),
        (GridQuery(80331, version="8"), "no version '8'.*available: 10, 9"),
        (GridQuery(80331, 5, 6), r"no grid kcid=5, bcid=6.*\(1, 1\), \(2, -1\)"),
    ],
)
def test_unknown_grids_are_explained(database, tmp_path, query, message):
    with pytest.raises(InfdbError, match=message):
        fetch_grids([query], tmp_path)


def test_all_unusable_nets_are_named(database, tmp_path):
    database.execute(
        "UPDATE pylovo.grid_result SET grid = NULL WHERE grid_result_id = 2;"
        """UPDATE pylovo.grid_result SET grid = '{"Circuit": {}}'"""
        " WHERE grid_result_id = 3"
    )
    message = r"80331_1_1 \(no net stored\), 80331_2_-1 \(not a pandapower net\)"
    with pytest.raises(InfdbError, match=message):
        fetch_grids([GridQuery(80331)], tmp_path)


def test_old_schema_is_reported_completely(database, tmp_path):
    database.execute(
        "ALTER TABLE pylovo.version DROP COLUMN created_at;"
        "ALTER TABLE pylovo.grid_result DROP COLUMN version_id CASCADE"
    )
    with pytest.raises(InfdbError) as error:
        fetch_grids([GridQuery(80331)], tmp_path)
    assert "pylovo.version column(s) created_at" in str(error.value)
    assert "pylovo.grid_result column(s) version_id" in str(error.value)


def test_half_a_grid_id_is_refused():
    with pytest.raises(ValueError, match="only together"):
        GridQuery(80331, kcid=1)


def test_list_grids(database):
    rows = [
        (r.version, r.kcid, r.bcid, r.transformer_kva, r.buildings)
        for r in list_grids(80331)
    ]
    assert rows == [("10", 1, 1, 400, 4), ("10", 2, -1, 630, 0), ("9", 1, 1, 250, 0)]
    assert list_grids(12345) == []
