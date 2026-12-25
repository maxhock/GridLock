import json
import logging

import pandapower as pp
import pandapower.networks as nw
import pytest
from gridlock_pandapower_grid.prepare import GridError, main, prepare
from pandapower.control import ConstControl, DiscreteTapControl


def run_main(monkeypatch, tmp_path, nets):
    request, response = tmp_path / "request.json", tmp_path / "response.json"
    request.write_text(json.dumps({"nets": nets}))
    monkeypatch.setattr("sys.argv", ["prepare", str(request), str(response)])
    main()
    return json.loads(response.read_text())["nets"]


@pytest.fixture
def small_net():
    net = pp.create_empty_network()
    hv, lv, end = (pp.create_bus(net, vn_kv=kv) for kv in (20.0, 0.4, 0.4))
    pp.create_ext_grid(net, hv)
    pp.create_transformer(net, hv, lv, "0.25 MVA 20/0.4 kV")
    pp.create_line(net, lv, end, 0.1, "NAYY 4x150 SE")
    pp.create_load(net, end, p_mw=0.01, scaling=0.5, const_z_p_percent=40, name="home")
    return net


def test_network_is_described_and_written(tmp_path):
    output = tmp_path / "nets" / "lv.json"
    answer = prepare({"network": "create_kerber_dorfnetz"}, output)
    original = nw.create_kerber_dorfnetz()
    assert answer["buses"] == len(original.bus)
    assert answer["slacks"] == [{"bus": 0, "vn_kv": 10.0}]
    assert list(answer["loads"]) == [str(i) for i in original.load.index]
    assert answer["loads"]["4"]["bus"] == original.load.bus[4]
    assert answer["loads"]["4"]["vn_kv"] == 0.4
    assert len(pp.from_json(str(output)).line) == len(original.line)


def test_only_instances_can_drive_the_prepared_net(small_net, tmp_path, caplog):
    pp.create_sgen(small_net, 2, p_mw=0.02, scaling=0.5)
    pp.create_storage(small_net, 2, p_mw=0.003, max_e_mwh=1)
    pp.create_asymmetric_load(small_net, 2, p_a_mw=0.001, p_b_mw=0.003)
    pp.create_ward(small_net, 2, ps_mw=0.001, qs_mvar=0, pz_mw=0.002, qz_mvar=0)
    pp.create_gen(small_net, 0, p_mw=1.0, vm_pu=1.0)
    source, output = tmp_path / "in.json", tmp_path / "out.json"
    pp.to_json(small_net, str(source))
    with caplog.at_level(logging.WARNING):
        prepare({"file": str(source)}, output)
    for removed in (
        "'load': '0.005 MW'",
        "'sgen': '0.01 MW'",
        "'storage': '0.003 MW'",
        "'asymmetric_load': '0.004 MW'",
        "'ward': '0.003 MW'",
        "'gen': '1 MW'",
    ):
        assert removed in caplog.text

    net = pp.from_json(str(output))
    pp.runpp(net)
    # What is left is the transformer's no-load loss.
    assert 0 < net.res_ext_grid.p_mw.sum() < 0.001
    net.load["p_mw"] = 0.01
    pp.runpp(net)
    assert net.res_load.p_mw[0] == pytest.approx(0.01, abs=1e-12)


def test_xlsx_with_extra_columns(small_net, tmp_path):
    small_net.load["consumer_vertex"] = 12
    small_net.load["remark"] = None
    pp.to_excel(small_net, str(tmp_path / "in.xlsx"))
    answer = prepare({"file": str(tmp_path / "in.xlsx")}, tmp_path / "out.json")
    load = answer["loads"]["0"]
    assert load["name"] == "home"
    assert load["attributes"]["consumer_vertex"] == 12
    assert load["attributes"]["remark"] is None
    assert "p_mw" not in load["attributes"]
    json.dumps(answer, allow_nan=False)


def test_dead_loads_are_not_offered(small_net, tmp_path, caplog):
    island = pp.create_bus(small_net, vn_kv=0.4)
    pp.create_load(small_net, island, p_mw=0.01)
    pp.create_load(small_net, 1, p_mw=0.01, in_service=False)
    pp.create_load(small_net, 1, p_mw=0.01)
    pp.to_json(small_net, str(tmp_path / "in.json"))
    answer = prepare({"file": str(tmp_path / "in.json")}, tmp_path / "out.json")
    assert list(answer["loads"]) == ["0", "3"]
    assert "loads [1, 2] are out of service or not connected" in caplog.text


def test_controllers_that_set_power_are_disabled(small_net, tmp_path, caplog):
    DiscreteTapControl(small_net, 0, 0.99, 1.01)
    ConstControl(small_net, "load", "p_mw", 0)
    pp.to_json(small_net, str(tmp_path / "in.json"))
    prepare({"file": str(tmp_path / "in.json")}, tmp_path / "out.json")
    net = pp.from_json(str(tmp_path / "out.json"))
    assert net.controller.in_service.tolist() == [True, False]
    assert "controller 1 disabled" in caplog.text


def test_random_networks_are_reproducible(tmp_path):
    source = {"network": "create_kerber_vorstadtnetz_kabel_1"}
    for name in "ab":
        prepare(source, tmp_path / f"{name}.json")
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_all_problems_are_reported_together(monkeypatch, tmp_path, small_net):
    small_net.ext_grid["in_service"] = False
    pp.to_json(small_net, str(tmp_path / "dark.json"))
    (tmp_path / "broken.json").write_text("{")
    (tmp_path / "list.json").write_text("[1]")
    sources = {
        "typo": {"network": "create_kerber_dorfnets"},
        "helper": {"network": "create_dickert_lv_feeders"},
        "gone": {"file": str(tmp_path / "gone.json")},
        "csv": {"file": str(tmp_path / "net.csv")},
        "broken": {"file": str(tmp_path / "broken.json")},
        "list": {"file": str(tmp_path / "list.json")},
        "dark": {"file": str(tmp_path / "dark.json")},
        "good": {"network": "simple_mv_open_ring_net"},
    }
    nets = {
        name: {"source": source, "output": str(tmp_path / f"{name}.out")}
        for name, source in sources.items()
    }
    with pytest.raises(SystemExit) as error:
        run_main(monkeypatch, tmp_path, nets)
    message = str(error.value)
    assert "typo: " in message and "did you mean create_kerber_dorfnetz" in message
    assert "helper: pandapower.networks has no network" in message
    assert "gone.json does not exist" in message
    assert "net.csv: expected one of ['.json', '.xlsx']" in message
    assert "broken.json cannot be read" in message
    assert "list.json cannot be read" in message
    assert "dark: no ext_grid in service" in message
    assert "good" not in message
    assert not (tmp_path / "response.json").exists()


def test_slack_generator_is_refused(small_net, tmp_path):
    pp.create_gen(small_net, 0, p_mw=0, slack=True)
    pp.to_json(small_net, str(tmp_path / "in.json"))
    with pytest.raises(GridError, match="replace it by an ext_grid"):
        prepare({"file": str(tmp_path / "in.json")}, tmp_path / "out.json")


def test_main_writes_the_response(monkeypatch, tmp_path):
    source = {"network": "simple_mv_open_ring_net"}
    nets = {"mv": {"source": source, "output": str(tmp_path / "mv.json")}}
    answer = run_main(monkeypatch, tmp_path, nets)
    assert answer["mv"]["buses"] == 7
    assert (tmp_path / "mv.json").exists()
