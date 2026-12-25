# house

A home with a heated building, an electric heat pump, optional cooling and household electricity.
It is a *site*: PV, batteries and a HEMS are simulators of their own, placed as its children.

## Physics

[EnergySim](https://github.com/Hosseini97/EnergySim) (MIT, JAX), pinned to commit `3b9406c`, does the thermal and machine physics:

- `RCNetworkBuilder` / `RCNetworkModel`: one room with two heat capacities, air and wall, connected to each other and to outdoors by thermal resistances;
  infiltration grows with wind and temperature difference; integration with Heun's method.
- `VariableCOPHeatPumpModel` and `VariableCOPAirConditionerModel`: electrical to thermal power, with a COP over outdoor temperature.

EnergySim's battery, PV and storage tank are not used.

What this folder adds:

- **Thermostat.** Power is proportional to how far the air is into the comfort band: full at `setpoint_c - comfort_band_k`, off at `setpoint_c + comfort_band_k`.
  EnergySim's thermostats keep their configuration as static JAX data, which would compile the model anew for every house.
- **Substeps.** The integrator diverges when a step exceeds twice the shortest time constant.
  Every step is split into substeps of at most a tenth of it; the thermostat acts in each, and the published power is the mean over the step.
- **Double precision.** EnergySim defaults to single precision, in which the small temperature changes of a heavy wall get lost.

## Behaviour

Nothing in the co-simulation acts on a house, so its trajectory is computed once at start-up.
The published forecast is a window of that trajectory: perfect foresight of weather and demand, without a PV or battery contribution.

Results per step: `p_w`, `q_var`, `household_w`, `heat_pump_w`, `heating_thermal_w`, `cooling_electrical_w`, `cooling_thermal_w` (negative: heat removed), and `room_temperature_c`, `wall_temperature_c` at the end of the step.

## Configuration

`simulator.yaml` lists every key with its unit and default. Required are two series and the heat pump size:

```yaml
type: house
config:
  weather: weather.csv       # temp_air_c, ghi_w_m2, wind_speed_m_s
  household: household.csv   # power_w, internal_gains_w
  heat_pump_power: 3 kW      # electrical
```

The default building loses roughly 180 W/K in cold weather.
`appliance_heat_fraction` of the household electricity heats the room; `internal_gains_w` is for heat beyond that, such as people.
The infiltration defaults are 0.1 + 0.011 per K + 0.034 per m/s air changes per hour, a fairly tight house.

## Limits

- One heated zone. No hot water, no heating buffer tank, no floor heating dynamics.
- Heat pump and air conditioner modulate freely down to zero: no minimum power, ramp, defrost or cycling losses, and no backup heater.
- Solar gain is horizontal irradiance times an effective aperture; window orientation and shading are not modelled.
- Not controllable: a HEMS sees the house's forecast but cannot shift its heating.
- Power does not depend on voltage; the power factor is constant.

- JAX must be imported before HELICS: `libhelics` exports parts of its own C++ runtime, and `ml_dtypes`, imported by JAX, then crashes with a segmentation fault.

## Speed

Measured on a shared 4-core machine: 0.4 to 0.7 s to compile, once per distinct combination of machine sizes, infiltration, volume and substep count.
Every further house takes about 4 ms for 96 steps plus a 96-step forecast, and 0.2 to 0.3 s for a year of 15-minute steps.

## Tests

```bash
uv run pytest
```
