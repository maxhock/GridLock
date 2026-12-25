"""Assemble EnergySim's thermal network, heat pump and air conditioner for a house."""

import math
from collections.abc import Mapping
from typing import Any

import equinox as eqx
import jax
import jax.numpy as jnp
import numpy as np
from energysim.core.models.air_conditioner_model import VariableCOPAirConditionerModel
from energysim.core.models.heat_pump_model import VariableCOPHeatPumpModel
from energysim.core.models.thermal_model import RCNetworkModel
from energysim.core.network_builder import RCNetworkBuilder
from energysim.core.shared.data_structs import (
    AirConditionerConfig,
    ExogenousData,
    HeatPumpConfig,
    ThermalConfig,
)

AMBIENT = "ambient"
AIR = "room_air_0"
WALL = "wall_0"
# `RCNetworkBuilder.compile` puts the ambient first and sorts the others by name.
AMBIENT_NODE, AIR_NODE, WALL_NODE = 0, 1, 2

# Heat capacity of a cubic metre of air as EnergySim's infiltration model has it.
AIR_WH_PER_M3_K = 1200.0 / 3600.0
SUBSTEPS_PER_TIME_CONSTANT = 10
# EnergySim always ramps and delays its variable-COP machines. Both act within
# minutes, which the mean power of a step does not show, so they are switched off.
INSTANT: dict[str, float] = {
    "min_electrical_power_w": 0.0,
    "ramp_rate_w_per_sec": math.inf,
    "tau_thermal_seconds": 1e-3,
}


class Thermostat(eqx.Module):
    """Modulates both machines in proportion to how far the air is into the band.

    EnergySim's own thermostats are not used: they keep the whole configuration as
    static JAX data, so every instance would compile its own copy of the model.
    """

    setpoint_c: jax.Array
    cooling_setpoint_c: jax.Array
    band_k: jax.Array
    heat_pump_max_w: jax.Array
    cooling_max_w: jax.Array

    def requests(self, air_c: jax.Array) -> tuple[jax.Array, jax.Array]:
        """Return the electrical power asked of the heat pump and air conditioner."""
        width = 2 * self.band_k
        heating = (self.setpoint_c + self.band_k - air_c) / width
        cooling = (air_c - self.cooling_setpoint_c + self.band_k) / width
        return (
            self.heat_pump_max_w * jnp.clip(heating, 0.0, 1.0),
            self.cooling_max_w * jnp.clip(cooling, 0.0, 1.0),
        )


class Building(eqx.Module):
    """The state and parameters of one house."""

    thermal: RCNetworkModel
    heat_pump: VariableCOPHeatPumpModel
    air_conditioner: VariableCOPAirConditionerModel
    thermostat: Thermostat


class Trace(eqx.Module):
    """What a house does in each step: mean powers, temperatures at the end."""

    heat_pump_w: np.ndarray
    heating_w: np.ndarray
    cooling_electrical_w: np.ndarray
    cooling_w: np.ndarray
    air_c: np.ndarray
    wall_c: np.ndarray


def build(config: Mapping[str, Any], ambient_c: float) -> Building:
    """Build a house whose air is at its initial temperature.

    The wall starts in equilibrium between that air and the ambient, so that a run
    does not begin with days of artificial cooling down or warming up.
    """
    if config["cooling_power"] > 0:
        gap = config["cooling_setpoint_c"] - config["setpoint_c"]
        if gap < 2 * config["comfort_band_k"]:
            raise ValueError(
                f"cooling_setpoint_c ({config['cooling_setpoint_c']}) must be at least "
                f"two comfort_band_k ({config['comfort_band_k']}) above setpoint_c "
                f"({config['setpoint_c']}), or the house heats and cools at once"
            )
    network = _network(config)
    conductance = np.asarray(network.A_matrix)[WALL_NODE]
    temperatures = np.array([ambient_c, config["initial_temperature_c"], 0.0])
    temperatures[WALL_NODE] = conductance @ temperatures / -conductance[WALL_NODE]

    heat_pump = HeatPumpConfig(
        model_type="variable_cop",
        max_electrical_power_w=config["heat_pump_power"],
        **INSTANT,
    )
    air_conditioner = AirConditionerConfig(
        model_type="variable_cop",
        max_electrical_power_w=config["cooling_power"],
        **INSTANT,
    )
    if config["cop"] is not None:
        flat = jnp.full_like(heat_pump.cop_values_heating, config["cop"])
        heat_pump = eqx.tree_at(lambda c: c.cop_values_heating, heat_pump, flat)
    if config["cooling_cop"] is not None:
        flat = jnp.full_like(air_conditioner.cop_values_cooling, config["cooling_cop"])
        air_conditioner = eqx.tree_at(
            lambda c: c.cop_values_cooling, air_conditioner, flat
        )
    return Building(
        thermal=RCNetworkModel(network, jnp.asarray(temperatures)),
        heat_pump=VariableCOPHeatPumpModel(heat_pump, n_rooms=1),
        air_conditioner=VariableCOPAirConditionerModel(air_conditioner, n_rooms=1),
        thermostat=Thermostat(
            setpoint_c=jnp.asarray(config["setpoint_c"], float),
            cooling_setpoint_c=jnp.asarray(config["cooling_setpoint_c"], float),
            band_k=jnp.asarray(config["comfort_band_k"], float),
            heat_pump_max_w=jnp.asarray(config["heat_pump_power"], float),
            cooling_max_w=jnp.asarray(config["cooling_power"], float),
        ),
    )


def _network(config: Mapping[str, Any]) -> ThermalConfig:
    builder = RCNetworkBuilder(n_rooms=1)
    builder.add_node(AIR, config["air_capacity"])
    builder.add_node(WALL, config["wall_capacity"])
    builder.add_resistor(AIR, WALL, config["resistance_air_wall"])
    builder.add_resistor(WALL, AMBIENT, config["resistance_wall_ambient"])
    builder.add_resistor(AIR, AMBIENT, config["resistance_window"])
    builder.set_infiltration(
        config["volume"],
        config["infiltration_base"],
        config["infiltration_stack"],
        config["infiltration_wind"],
    )
    for heat in ("heating_w", "cooling_w", "occupancy_gains_w", "device_gains_w"):
        builder.add_input_mapping(heat, AIR, room_index=0)
    to_wall = config["solar_wall_fraction"]
    builder.add_input_mapping("solar_gains_w", WALL, room_index=0, fraction=to_wall)
    builder.add_input_mapping("solar_gains_w", AIR, room_index=0, fraction=1 - to_wall)
    return builder.compile()


def exogenous(
    config: Mapping[str, Any],
    weather: Mapping[str, np.ndarray],
    household: Mapping[str, np.ndarray],
) -> ExogenousData:
    """Turn the series into EnergySim's inputs, one row per step."""
    unused = np.zeros_like(household["power_w"])
    return ExogenousData(
        ambient_temp=weather["temp_air_c"],
        solar_irradiance_w_m2=weather["ghi_w_m2"],
        wind_speed_m_s=weather["wind_speed_m_s"],
        solar_gains_w=config["solar_aperture"] * weather["ghi_w_m2"],
        occupancy_gains_w=household["internal_gains_w"],
        device_gains_w=config["appliance_heat_fraction"] * household["power_w"],
        base_load_w=household["power_w"],
        time_of_year_seconds=unused,
        price=unused,
        ev_charger_load_w=unused,
        dishwasher_load_w=unused,
        clothes_dryer_load_w=unused,
        water_heater_load_w=unused,
        cooking_load_w=unused,
    )


def count_substeps(building: Building, exo: ExogenousData, step_s: float) -> int:
    """Return how many substeps keep EnergySim's explicit integrator accurate.

    Heun's method diverges once a substep exceeds twice the shortest time constant.
    The thermostat counts too: it acts on the air like one more thermal conductance.
    Powers of two, so that similar houses share one compiled model.
    """
    network = building.thermal.config
    conductance = -np.diag(np.asarray(network.A_matrix)).astype(float)
    ambient = np.asarray(exo.ambient_temp)
    warmest = max(float(building.thermostat.cooling_setpoint_c), ambient.max())
    air_changes = (
        network.inf_k1
        + network.inf_k2 * (warmest - ambient.min())
        + network.inf_k3 * np.max(exo.wind_speed_m_s)
    )
    heat_pump, ac = building.heat_pump, building.air_conditioner
    heating_w = heat_pump.config.max_electrical_power_w * heat_pump.cop_values.max()
    cooling_w = ac.config.max_electrical_power_w * ac.cop_values.max()
    thermostat = max(heating_w, cooling_w) / (2 * building.thermostat.band_k)
    conductance[AIR_NODE] += (
        air_changes * network.room_vol_m3 * AIR_WH_PER_M3_K + thermostat
    )
    fastest = np.max(conductance * np.asarray(network.C_inv_vector))
    needed = max(1.0, step_s * fastest * SUBSTEPS_PER_TIME_CONSTANT)
    return 2 ** math.ceil(math.log2(needed))


def roll(building: Building, exo: ExogenousData, step_s: float) -> Trace:
    """Simulate a house over every row of its inputs."""
    substeps = count_substeps(building, exo, step_s)
    trace = _roll(building, exo, jnp.asarray(step_s / substeps), substeps)
    return jax.tree.map(np.asarray, trace)


@eqx.filter_jit
def _roll(
    building: Building, exo: ExogenousData, substep_s: jax.Array, substeps: int
) -> Trace:
    # Instances share the compiled code because only their arrays differ; what
    # EnergySim marks as static (machine sizes, infiltration) is part of the key.
    def step(building: Building, now: ExogenousData) -> tuple[Building, Trace]:
        # EnergySim takes over a new ambient at the end of a substep, which would
        # let the first one of every step still see the previous weather.
        building = eqx.tree_at(
            lambda b: b.thermal.T_vector,
            building,
            building.thermal.T_vector.at[AMBIENT_NODE].set(now.ambient_temp),
        )

        def substep(b: Building, _: None) -> tuple[Building, tuple[jax.Array, ...]]:
            heat_w, cool_w = b.thermostat.requests(b.thermal.T_vector[AIR_NODE])
            heat_pump, hp = b.heat_pump.step(heat_w[None], now, substep_s)
            cooler, ac = b.air_conditioner.step(cool_w[None], now, substep_s)
            thermal = b.thermal.step(
                hp.thermal_power_w, ac.thermal_power_w, 0.0, now, substep_s
            )
            powers = (
                hp.electrical_power_w[0],
                hp.thermal_power_w[0],
                ac.electrical_power_w[0],
                ac.thermal_power_w[0],
            )
            return Building(thermal, heat_pump, cooler, b.thermostat), powers

        building, powers = jax.lax.scan(substep, building, length=substeps)
        temperatures = building.thermal.T_vector
        means = [power.mean() for power in powers]
        return building, Trace(*means, temperatures[AIR_NODE], temperatures[WALL_NODE])

    return jax.lax.scan(step, building, exo)[1]
