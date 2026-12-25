import numpy as np
import pytest
from gridlock_hems.mpc import optimise
from gridlock_hems.storage import Storage


def storage(energy_wh=0.0, **changes):
    values = {
        "energy_wh": energy_wh,
        "min_energy_wh": 0.0,
        "max_energy_wh": 5000.0,
        "max_charge_w": 3000.0,
        "max_discharge_w": 3000.0,
        "rated_charge_w": 3000.0,
        "rated_discharge_w": 3000.0,
        "charge_efficiency": 0.9,
        "discharge_efficiency": 0.9,
    }
    return Storage(**{**values, **changes})


def test_buys_cheap_exactly_what_the_expensive_hour_needs():
    # 0.30 / (0.9 * 0.9) = 0.37 < 0.50, so shifting pays. Free energy follows, so
    # nothing beyond the 1 kW of hour 1 is worth buying in hour 0.
    prices = np.array([0.3, 0.5, 0.0, 0.0, 0.0])
    plan = optimise(np.array([0.0, 1000, 0, 0, 0]), [storage()], prices, 0.0, 1.0)

    assert plan.charge_w[0, 0] == pytest.approx(1000 / 0.81)
    assert plan.discharge_w[0, 1] == pytest.approx(1000)
    assert plan.grid_w[1] == pytest.approx(0, abs=1e-6)
    assert plan.cost_eur == pytest.approx(0.3 / 0.81)


def test_does_not_shift_when_losses_eat_the_price_difference():
    prices = np.array([0.30, 0.35, 0.30, 0.30])
    plan = optimise(np.array([0.0, 1000, 0, 0]), [storage()], prices, 0.0, 1.0)

    assert plan.charge_w == pytest.approx(0, abs=1e-6)
    assert plan.cost_eur == pytest.approx(0.35)


def test_energy_left_is_worth_the_average_price():
    # Average 0.3: stored energy saves 0.27 per kWh later. Hour 0 fills up to the
    # power limit at 0.1 / 0.9, hour 1 stores nothing at 0.5 / 0.9.
    plan = optimise(np.zeros(2), [storage()], np.array([0.1, 0.5]), 0.0, 1.0)

    assert plan.charge_w[0] == pytest.approx([3000, 0], abs=1e-6)


def test_surplus_is_stored_only_if_it_saves_more_than_it_earns():
    net_load = np.array([-1000.0, 1000.0])
    prices = np.full(2, 0.30)

    cheap_export = optimise(net_load, [storage()], prices, 0.08, 1.0)
    dear_export = optimise(net_load, [storage()], prices, 0.29, 1.0)

    assert cheap_export.charge_w[0, 0] == pytest.approx(1000)
    assert cheap_export.discharge_w[0, 1] == pytest.approx(810)
    assert dear_export.charge_w == pytest.approx(0, abs=1e-6)


def test_constant_price_gives_no_reason_to_cycle():
    lossless = storage(2000.0, charge_efficiency=1.0, discharge_efficiency=1.0)
    plan = optimise(np.zeros(6), [lossless], np.full(6, 0.3), 0.08, 1.0)

    assert plan.charge_w == pytest.approx(0, abs=1e-6)
    assert plan.discharge_w == pytest.approx(0, abs=1e-6)


def test_equally_cheap_plans_use_stored_energy_first():
    # At a constant price any hour is as good as another; the first one is chosen.
    plan = optimise(np.full(4, 900.0), [storage(1000.0)], np.full(4, 0.3), 0.08, 1.0)

    assert plan.discharge_w[0] == pytest.approx([900, 0, 0, 0], abs=1e-6)


@pytest.mark.parametrize("export_price", [0.08, -0.02])
@pytest.mark.parametrize("price_shift", [0.0, -0.1, -0.25])
def test_schedule_is_physical_for_any_prices(price_shift, export_price):
    rng = np.random.default_rng(1)
    step_h = 0.25
    storages = [
        storage(300.0, min_energy_wh=250.0, max_discharge_w=180.0),
        storage(4000.0, max_charge_w=500.0, rated_charge_w=700.0),
    ]
    for _ in range(10):
        net_load = rng.normal(0, 2500, 48)
        prices = rng.uniform(0.1, 0.4, 48) + price_shift
        plan = optimise(net_load, storages, prices, export_price, step_h)

        power = plan.charge_w - plan.discharge_w
        assert plan.grid_w == pytest.approx(net_load + power.sum(axis=0))
        assert np.minimum(plan.charge_w, plan.discharge_w).max() < 1e-3
        for unit, charge, discharge in zip(
            storages, plan.charge_w, plan.discharge_w, strict=True
        ):
            assert charge.min() > -1e-3 and charge.max() < unit.rated_charge_w + 1e-3
            assert discharge.max() < unit.rated_discharge_w + 1e-3
            assert charge[0] < unit.max_charge_w + 1e-3
            assert discharge[0] < unit.max_discharge_w + 1e-3
            gain = unit.charge_efficiency * charge
            energy = unit.energy_wh + step_h * np.cumsum(
                gain - discharge / unit.discharge_efficiency
            )
            assert energy.min() > unit.min_energy_wh - 1e-2
            assert energy.max() < unit.max_energy_wh + 1e-2


def test_negative_price_fills_the_storage():
    plan = optimise(
        np.full(4, 500.0), [storage(2500.0)], np.array([0.3, -0.1, -0.1, 0.3]), 0.08, 1
    )

    assert plan.charge_w[0, 1:3].sum() * 0.9 == pytest.approx(
        5000 - 2500 + plan.discharge_w[0, 0] / 0.9
    )
    assert plan.discharge_w[0, 1:3] == pytest.approx(0, abs=1e-6)


def test_import_limit_is_prepared_for():
    net_load = np.array([0.0, 0.0, 4000.0])
    prices = np.full(3, 0.3)
    free = optimise(net_load, [storage()], prices, 0.0, 1.0)
    limited = optimise(net_load, [storage()], prices, 0.0, 1.0, max_import_w=2000.0)

    assert free.grid_w.max() == pytest.approx(4000)
    assert limited.grid_w.max() == pytest.approx(2000)
    assert limited.charge_w.sum() * 0.81 == pytest.approx(2000)


@pytest.mark.parametrize("max_import_w", [None, 2000.0])
def test_the_present_power_limit_counts_for_the_first_step_only(max_import_w):
    # Empty: nothing can be discharged now, but in hour 2 what hour 1 has stored.
    empty = storage(0.0, max_discharge_w=0.0)
    net_load = np.array([1000.0, 0.0, 4000.0])
    prices = np.array([0.9, 0.1, 0.9])
    plan = optimise(net_load, [empty], prices, 0.0, 1.0, max_import_w)

    assert plan.discharge_w[0, 0] == pytest.approx(0, abs=1e-6)
    assert plan.discharge_w[0, 2] > 1500


def test_a_full_storage_plans_to_charge_again_below_an_import_limit():
    # The limit must leave room for a power that a full storage cannot take right now.
    full = storage(5000.0, max_charge_w=0.0)
    prices = np.array([0.9, 0.1, 0.9])
    plan = optimise(np.array([3000.0, 0, 3000]), [full], prices, 0.0, 1.0, 9999.0)

    assert plan.discharge_w[0, 0] == pytest.approx(3000)
    assert plan.charge_w[0, 1] == pytest.approx(3000)


def test_import_limit_holds_at_negative_prices():
    plan = optimise(
        np.array([4000.0]), [storage(5000.0)], np.array([-0.1]), 0.0, 1.0, 2500.0
    )

    assert plan.grid_w[0] == pytest.approx(2500)


def test_import_limit_that_cannot_be_kept_is_exceeded_as_little_as_possible():
    plan = optimise(
        np.array([9000.0]), [storage(5000.0)], np.array([0.3]), 0.0, 1.0, 1000.0
    )

    assert plan.grid_w[0] == pytest.approx(6000)


@pytest.mark.parametrize("energy_wh", [-0.001, 5000.001, 5400.0])
def test_energy_outside_the_limits_still_has_a_plan(energy_wh):
    net_load = np.array([-1000.0, 1000.0])
    plan = optimise(net_load, [storage(energy_wh)], np.full(2, 0.3), 0.08, 1.0)

    assert np.isfinite(plan.charge_w).all()
    if energy_wh > 5000:
        assert plan.charge_w[0, 0] == pytest.approx(0, abs=1e-6)


def test_result_does_not_depend_on_earlier_problems():
    rng = np.random.default_rng(2)
    # Few distinct prices make many schedules equally cheap.
    problems = [
        (rng.normal(0, 1000, 24), [storage(e)], rng.choice([0.2, 0.3], 24), 0.08, 1.0)
        for e in (0.0, 2500.0, 5000.0)
    ]
    forward = [optimise(*problem) for problem in problems]
    backward = [optimise(*problem) for problem in reversed(problems)][::-1]

    for one, other in zip(forward, backward, strict=True):
        assert np.array_equal(one.charge_w, other.charge_w)
        assert np.array_equal(one.discharge_w, other.discharge_w)
