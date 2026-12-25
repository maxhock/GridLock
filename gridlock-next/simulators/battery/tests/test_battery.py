import random
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from gridlock_battery import Battery
from gridlock_sdk import Clock, Context, simulate

DEFAULTS = {
    "capacity": 5000.0,
    "power": 4000.0,
    "efficiency": 0.96,
    "initial_soc": 0.5,
    "min_soc": 0.1,
    "max_soc": 1.0,
}


def make_context(steps=96, step_s=900.0, wired=True, **config):
    return Context(
        name="house/battery",
        config={**DEFAULTS, **config},
        clock=Clock(datetime(2023, 1, 1), step_s, steps),
        inputs=frozenset({"setpoint_w"} if wired else ()),
        outputs=frozenset({"p_w", "q_var"} | ({"state"} if wired else set())),
    )


def run(setpoint, **options):
    """Simulate with set points chosen from the step and the announced state."""
    return simulate(
        Battery,
        make_context(**options),
        lambda step, early: {"setpoint_w": setpoint(step, early["state"])},
    )


def within_limits(seed):
    rng = random.Random(seed)
    return lambda step, state: rng.uniform(
        -state["max_discharge_w"], state["max_charge_w"]
    )


def announced_energies(results):
    return [r.early["state"]["energy_wh"] for r in results]


def test_manifest_defaults_are_the_tested_ones():
    manifest = yaml.safe_load(
        (Path(__file__).parents[1] / "simulator.yaml").read_text("utf-8")
    )
    fields = manifest["config"]
    assert fields.keys() == DEFAULTS.keys()
    optional = {k: f["default"] for k, f in fields.items() if "default" in f}
    assert optional == {k: DEFAULTS[k] for k in optional}


def test_state_message_follows_the_contract():
    state = run(lambda step, state: 0.0, steps=1)[0].early["state"]
    numbers = {k: v for k, v in state.items() if k != "kind"}
    assert state["kind"] == "storage"
    assert numbers.keys() == {
        "energy_wh",
        "min_energy_wh",
        "max_energy_wh",
        "max_charge_w",
        "max_discharge_w",
        "rated_charge_w",
        "rated_discharge_w",
        "charge_efficiency",
        "discharge_efficiency",
    }
    assert state["max_energy_wh"] == pytest.approx(5000)
    assert state["min_energy_wh"] == pytest.approx(500, rel=0.1)
    assert state["min_energy_wh"] < state["energy_wh"] < state["max_energy_wh"]
    assert state["max_charge_w"] == pytest.approx(4000)
    assert state["max_discharge_w"] == pytest.approx(4000)
    # The cells lose something on top of the converter's 4 %.
    assert 0.9 < state["charge_efficiency"] < 0.96
    assert 0.9 < state["discharge_efficiency"] < 0.96


@pytest.mark.parametrize("step_s", [60.0, 900.0, 3600.0])
@pytest.mark.parametrize("seed", range(5))
def test_every_set_point_within_the_announced_limits_is_achieved(seed, step_s):
    asked = []
    choose = within_limits(seed)

    def setpoint(step, state):
        asked.append(choose(step, state))
        return asked[-1]

    results = run(setpoint, step_s=step_s, steps=int(86400 / step_s))
    # `simulate` calls the inputs once per step, so the lists line up.
    assert [r.outputs["p_w"] for r in results] == pytest.approx(asked, abs=1e-6)


@pytest.mark.parametrize("sign", [1, -1])
def test_the_announced_limits_themselves_are_achieved_until_full_or_empty(sign):
    limit = "max_charge_w" if sign > 0 else "max_discharge_w"
    results = run(lambda step, state: sign * state[limit], steps=16)
    for result in results:
        expected = sign * result.early["state"][limit]
        assert result.outputs["p_w"] == pytest.approx(expected, abs=1e-6)
    end = results[-1]
    assert end.recorded["soc"] == pytest.approx(1.0 if sign > 0 else 0.1)
    assert end.outputs["p_w"] == pytest.approx(0, abs=1e-6)


@pytest.mark.parametrize("asked", [1e6, -1e6])
def test_an_excessive_set_point_is_cut_to_the_announced_limit(asked):
    limit = "max_charge_w" if asked > 0 else "max_discharge_w"
    for result in run(lambda step, state: asked, steps=16):
        power = result.outputs["p_w"]
        assert abs(power) == pytest.approx(result.early["state"][limit], abs=1e-6)
        assert power * asked >= 0
        assert 0.1 <= result.recorded["soc"] <= 1.0


def test_stored_energy_changes_by_power_minus_losses():
    results = run(within_limits(3), step_s=60.0, steps=1440)
    energies = announced_energies(results)
    for before, after, result in zip(energies, energies[1:], results, strict=False):
        delivered = (result.outputs["p_w"] - result.recorded["loss_w"]) / 60
        assert result.recorded["loss_w"] >= 0
        assert after == result.recorded["energy_wh"]
        assert after - before == pytest.approx(delivered, abs=0.2)


def test_the_energy_error_of_a_quarter_hour_step_stays_small():
    # SimSES holds the cell voltage of the start of a step for the whole step.
    results = run(within_limits(3))
    throughput = sum(abs(r.outputs["p_w"]) / 4 for r in results)
    gained = sum((r.outputs["p_w"] - r.recorded["loss_w"]) / 4 for r in results)
    change = results[-1].recorded["energy_wh"] - announced_energies(results)[0]
    assert change == pytest.approx(gained, abs=0.01 * throughput)


@pytest.mark.parametrize("fraction", [0.25, 1.0, -0.25, -1.0])
def test_announced_efficiencies_never_promise_too_much(fraction):
    results = run(lambda step, state: fraction * 4000, step_s=60.0, steps=30)
    state = results[0].early["state"]
    energy = sum(r.outputs["p_w"] for r in results) / 60
    change = results[-1].recorded["energy_wh"] - state["energy_wh"]
    promised = (
        energy * state["charge_efficiency"]
        if fraction > 0
        else energy / state["discharge_efficiency"]
    )
    assert change >= promised - 0.005 * abs(energy)
    # Exact at rated power; below it the cells lose less.
    tolerance = 0.005 if abs(fraction) == 1 else 0.05
    assert change == pytest.approx(promised, rel=tolerance)


def test_a_better_converter_loses_less():
    def loss(efficiency):
        results = run(lambda step, state: 2000.0, steps=1, efficiency=efficiency)
        return results[0].recorded["loss_w"]

    assert 0 < loss(1.0) < loss(0.96) < loss(0.9)
    assert loss(0.9) - loss(1.0) == pytest.approx(200, rel=0.05)


@pytest.mark.parametrize("scale", [0.1, 1, 200])
def test_size_scales_power_and_energy_alike(scale):
    results = run(
        lambda step, state: scale * 2000.0,
        steps=4,
        capacity=5000.0 * scale,
        power=4000.0 * scale,
    )
    reference = run(lambda step, state: 2000.0, steps=4)
    for scaled, plain in zip(results, reference, strict=True):
        assert scaled.recorded["soc"] == pytest.approx(plain.recorded["soc"])
        assert scaled.recorded["loss_w"] == pytest.approx(
            scale * plain.recorded["loss_w"]
        )


def test_idles_without_a_controller():
    results = simulate(Battery, make_context(wired=False))
    assert all(not r.early for r in results)
    assert all(r.outputs == {"p_w": 0, "q_var": 0} for r in results)
    assert results[-1].recorded["soc"] == 0.5


def test_a_wired_but_missing_set_point_is_an_error():
    with pytest.raises(KeyError, match="setpoint_w"):
        simulate(Battery, make_context(), lambda step, early: {})


@pytest.mark.parametrize(
    "config",
    [{"initial_soc": 0.05}, {"max_soc": 0.4}, {"min_soc": 0.5, "max_soc": 0.5}],
)
def test_an_inconsistent_state_of_charge_window_is_refused(config):
    with pytest.raises(ValueError, match="house/battery: needs min_soc"):
        Battery(make_context(**config))


def test_more_power_than_the_cells_can_take_is_refused():
    with pytest.raises(ValueError, match=r"house/battery: power 10000 W .* 5000 Wh"):
        Battery(make_context(power=10000.0))
