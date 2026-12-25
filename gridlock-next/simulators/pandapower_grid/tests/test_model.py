from datetime import datetime

import numpy as np
import pandapower as pp
import pytest
from gridlock_pandapower_grid import PandapowerGrid
from gridlock_pandapower_grid.prepare import prepare
from gridlock_sdk import Clock, Context, simulate
from pandapower.control import DiscreteTapControl
from pandapower.toolbox import merge_nets

CLOCK = Clock(datetime(2023, 1, 1), 900.0, 4)
KERBER = {"network": "create_kerber_landnetz_kabel_1"}


def context(net, loads, *, steps=1, nested=False, reads=None, record_lines=False):
    """Wire `loads` as the core does; `reads` are the loads whose voltage is read."""
    inputs = {f"load_{i}/{q}" for i in loads for q in ("p_w", "q_var")}
    reads = loads if reads is None else reads
    return Context(
        name="lv",
        config={"net": str(net), "record_lines": record_lines},
        clock=Clock(CLOCK.start, CLOCK.step_s, steps),
        inputs=frozenset(inputs | ({"slack/vm_pu"} if nested else set())),
        outputs=frozenset({"p_w", "q_var", *(f"load_{i}/vm_pu" for i in reads)}),
    )


def powers(values):
    """Build inputs from {load: (W, var)}."""
    return {
        f"load_{i}/{quantity}": value
        for i, pair in values.items()
        for quantity, value in zip(("p_w", "q_var"), pair, strict=True)
    }


@pytest.fixture(scope="module")
def kerber(tmp_path_factory):
    path = tmp_path_factory.mktemp("nets") / "kerber.json"
    prepare(KERBER, path)
    return path


def write(net, tmp_path, name="net"):
    source, output = tmp_path / f"{name}.in.json", tmp_path / f"{name}.json"
    pp.to_json(net, str(source))
    prepare({"file": str(source)}, output)
    return output


@pytest.mark.parametrize(
    "network",
    [
        "create_kerber_landnetz_kabel_1",  # radial, one slack
        "mv_oberrhein",  # two slacks
        "example_multivoltage",  # generators, three-winding transformer, shunts
        "create_cigre_network_mv",  # loads at the slack side of transformers
    ],
)
def test_agrees_with_a_plain_pandapower_run(network, tmp_path):
    prepare({"network": network}, tmp_path / "net.json")
    reference = pp.from_json(str(tmp_path / "net.json"))
    loads = list(reference.load.index)
    reference.load["p_mw"] = np.linspace(0.001, 0.002, len(loads))
    reference.load["q_mvar"] = 0.0005
    pp.runpp(reference, lightsim2grid=False)
    given = powers(
        {i: (p * 1e6, 500.0) for i, p in zip(loads, reference.load.p_mw, strict=True)}
    )

    ctx = context(tmp_path / "net.json", loads, record_lines=True)
    [step] = simulate(PandapowerGrid, ctx, lambda *_: given)
    slack = reference.res_ext_grid
    assert step.outputs["p_w"] == pytest.approx(slack.p_mw.sum() * 1e6, abs=0.1)
    assert step.outputs["q_var"] == pytest.approx(slack.q_mvar.sum() * 1e6, abs=0.1)
    for index, bus in reference.load.bus.items():
        expected = reference.res_bus.vm_pu[bus]
        assert step.outputs[f"load_{index}/vm_pu"] == pytest.approx(expected, abs=1e-7)
    loading = reference.res_line.loading_percent
    recorded = step.recorded
    assert recorded["max_line_loading_percent"] == pytest.approx(loading.max())
    assert recorded["line_0/loading_percent"] == pytest.approx(loading[0], abs=1e-4)


def test_slack_feeds_a_load_at_its_own_bus(tmp_path):
    net = pp.create_empty_network()
    buses = [pp.create_bus(net, vn_kv=0.4) for _ in range(2)]
    pp.create_ext_grid(net, buses[0])
    pp.create_line(net, *buses, 0.1, "NAYY 4x150 SE")
    for bus in buses:
        pp.create_load(net, bus, p_mw=0)
    given = powers({0: (3000.0, 100.0), 1: (0.0, 0.0)})
    [step] = simulate(
        PandapowerGrid, context(write(net, tmp_path), [0, 1]), lambda *_: given
    )
    assert step.outputs["p_w"] == pytest.approx(3000.0, abs=0.1)


def test_energy_balance_and_signs(kerber):
    ctx = context(kerber, [0, 1, 2], steps=2)
    demand = {i: (5000.0, 500.0) for i in range(3)}
    feed_in = {i: (-5000.0, 0.0) for i in range(3)}
    drawing, feeding = simulate(
        PandapowerGrid, ctx, lambda step, _: powers([demand, feed_in][step])
    )
    for step, net_load in ((drawing, 15000.0), (feeding, -15000.0)):
        losses = step.recorded["losses_w"]
        assert losses > 0
        assert step.outputs["p_w"] == pytest.approx(net_load + losses, abs=0.1)
    assert drawing.outputs["load_0/vm_pu"] < feeding.outputs["load_0/vm_pu"]


def test_every_load_voltage_is_recorded_once(kerber):
    ctx = context(kerber, [0, 1], reads=[1])
    [step] = simulate(PandapowerGrid, ctx, lambda *_: powers({0: (1e3, 0), 1: (0, 0)}))
    assert set(step.outputs) == {"p_w", "q_var", "load_1/vm_pu"}
    recorded = {k for k in step.recorded if k.endswith("/vm_pu")}
    assert recorded == {f"load_{i}/vm_pu" for i in range(8)} - {"load_1/vm_pu"}
    assert not any(k.startswith("line_") for k in step.recorded)


def test_result_does_not_depend_on_history(kerber):
    ctx = context(kerber, [0, 1], nested=True)
    given = powers({0: (4000.0, 0.0), 1: (2000.0, 300.0)}) | {"slack/vm_pu": 0.97}
    other = powers({0: (-9000.0, 0.0), 1: (30000.0, 0.0)}) | {"slack/vm_pu": 1.05}
    fresh, used = PandapowerGrid(ctx), PandapowerGrid(ctx)
    used.solve(other)
    used.end_step()
    assert used.solve(given) == fresh.solve(given)


def test_slack_voltage_moves_the_whole_grid(kerber):
    ctx = context(kerber, [0], nested=True)
    grid = PandapowerGrid(ctx)
    idle = powers({0: (0.0, 0.0)})
    unset = grid.solve(idle)["load_0/vm_pu"]
    low = grid.solve(idle | {"slack/vm_pu": 0.95})["load_0/vm_pu"]
    assert low == pytest.approx(0.95 * unset, rel=1e-3)
    assert grid.solve(idle)["load_0/vm_pu"] == unset


def test_overload_names_step_and_load(kerber):
    grid = PandapowerGrid(context(kerber, [0]))
    grid.begin_step(7, CLOCK.start)
    message = r"lv: .* step 7 .*Total load 90000\.0 kW.*largest is load 0"
    with pytest.raises(RuntimeError, match=message):
        grid.solve(powers({0: (9e7, 0.0)}))


def test_port_for_an_unknown_load_is_refused(kerber):
    with pytest.raises(ValueError, match="the net has no load 99"):
        PandapowerGrid(context(kerber, [99]))


@pytest.fixture
def tap_net(tmp_path):
    net = pp.create_empty_network()
    hv, mv, end = (pp.create_bus(net, vn_kv=kv) for kv in (110.0, 20.0, 20.0))
    pp.create_ext_grid(net, hv)
    pp.create_transformer(net, hv, mv, "25 MVA 110/20 kV")
    pp.create_line(net, mv, end, 10.0, "NA2XS2Y 1x240 RM/25 12/20 kV")
    pp.create_load(net, end, p_mw=0)
    DiscreteTapControl(net, 0, 0.99, 1.01)
    return write(net, tmp_path)


def test_tap_changer_regulates_and_keeps_its_position(tap_net):
    demand = [0.0, 1.5e7, 1.5e7, 0.0]
    steps = simulate(
        PandapowerGrid,
        context(tap_net, [0], steps=4),
        lambda step, _: powers({0: (demand[step], demand[step] / 2)}),
    )
    taps = [step.recorded["trafo_0/tap_pos"] for step in steps]
    assert taps[1] < taps[0]
    assert taps[2] == taps[1]
    # Without a load the voltage is too high for the position of the step before.
    assert taps[3] > taps[2]


def test_tap_changer_starts_every_solve_from_the_committed_position(tap_net):
    ctx = context(tap_net, [0])
    heavy, idle = powers({0: (1.5e7, 7.5e6)}), powers({0: (0.0, 0.0)})
    tried, fresh = PandapowerGrid(ctx), PandapowerGrid(ctx)
    before = tried.solve(idle)
    tried.solve(heavy)
    assert tried.solve(idle) == before == fresh.solve(idle)
    tried.solve(heavy)
    fresh.end_step()
    tried.end_step()
    assert tried.end_step()["trafo_0/tap_pos"] != fresh.end_step()["trafo_0/tap_pos"]


def test_nested_grids_equal_one_merged_grid(kerber, tmp_path):
    """Iterating a 10 kV feeder and an LV grid by hand gives the merged solution."""
    lv = pp.from_json(str(kerber))
    mv = pp.create_empty_network()
    source, station = (pp.create_bus(mv, vn_kv=10.0) for _ in range(2))
    pp.create_ext_grid(mv, source, vm_pu=1.02)
    pp.create_line(mv, source, station, 15.0, "NA2XS2Y 1x95 RM/25 12/20 kV")
    pp.create_load(mv, station, p_mw=0)
    homes = {i: (12000.0, 2000.0) for i in lv.load.index}

    upper = PandapowerGrid(context(write(mv, tmp_path, "mv"), [0]))
    lower = PandapowerGrid(context(kerber, list(homes), nested=True))
    given, below = powers(homes), {}
    for _ in range(12):
        below = lower.solve(given)
        above = upper.solve(powers({0: (below["p_w"], below["q_var"])}))
        given["slack/vm_pu"] = above["load_0/vm_pu"]

    lv.load["p_mw"], lv.load["q_mvar"] = 0.012, 0.002
    lv_slack = lv.ext_grid.bus[0]
    lv.ext_grid = lv.ext_grid.iloc[:0]
    mv.load = mv.load.iloc[:0]
    merged, moved = merge_nets(mv, lv, validate=False, return_net2_reindex_lookup=True)
    pp.create_switch(merged, station, moved["bus"][lv_slack], et="b")
    pp.runpp(merged)

    assert above["load_0/vm_pu"] == pytest.approx(
        merged.res_bus.vm_pu[station], abs=1e-6
    )
    assert above["p_w"] == pytest.approx(merged.res_ext_grid.p_mw[0] * 1e6, abs=0.1)
    for index in homes:
        bus = moved["bus"][lv.load.bus[index]]
        assert below[f"load_{index}/vm_pu"] == pytest.approx(
            merged.res_bus.vm_pu[bus], abs=1e-6
        )
