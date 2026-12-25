# dwelling

A whole residential building simulated by [NREL OCHRE](https://github.com/NREL/OCHRE) 0.9.2:
RC envelope with solar gains, infiltration and occupancy, HVAC with thermostat, water heater, lighting and
appliances. It is a second home model beside `house`; experiments can use either as a site.

All physics is OCHRE's. This folder only aligns the clock, converts units and passes results on.
A test compares a day at 1 min and at 15 min steps with OCHRE's own `Dwelling.simulate()`: the numbers are identical.

```yaml
id: home
type: dwelling
placement: 4
config: {hpxml: home.xml, schedule: schedules.csv, weather: city.epw}
```

| Key | Meaning | Default |
|---|---|---|
| `hpxml` | building description, HPXML as written by OS-HPXML, ResStock or BEopt; needs `schedule` and `weather` too | shipped house |
| `schedule` | annual occupancy, appliance and hot water schedule (OS-HPXML/ResStock column names) | schedule of the shipped house |
| `weather` | annual weather, EPW | Denver TMY3 |
| `initialization` | warm-up before the run | `24h` |
| `seed` | seed of the random initial state | from the instance name |

The defaults are files inside the installed `ochre-nrel` package (`ochre/defaults/`): `Input Files/bldg0112631-up11.xml`,
an all-electric ResStock house in **Denver, Colorado** with an air-source heat pump and a heat pump water heater,
`Input Files/bldg0112631_schedule.csv` and `Weather/USA_CO_Denver.Intl.AP.725650_TMY3.epw`.

## Results

`p_w` and `q_var` (positive = drawn), plus `indoor_temperature_c` and `outdoor_temperature_c` at the start of the step,
`hvac_heating_w`, `hvac_cooling_w`, `water_heating_w` (electric) and `gas_w` (fuel).

## Forecast

Nothing in a run influences the dwelling, so OCHRE simply runs `forecast_steps` ahead of the co-simulation and the `state`
message holds what the home will draw. It is a perfect forecast and costs no second simulation.

## Limits

- **Voltage**: `reads_voltage` is false. OCHRE takes a voltage only when it advances a step, so it cannot be asked
  again with a better one. Besides, 0.9.2 exchanges the active and reactive ZIP coefficients away from 1 pu
  (`Equipment.run_zip`). Reactive power is OCHRE's at 1 pu.
- **Control**: OCHRE's thermostat and water heater set points cannot be controlled from an experiment.
- **Time**: the step must be whole minutes and divide one hour, and the start must be a multiple of it after midnight.
  Below 5 min thermostats cycle; from 5 min on OCHRE uses its ideal-capacity HVAC and water heater.
  The run, with warm-up and forecast, must lie within one calendar year that is not a leap year,
  because OCHRE matches its 365-day input files that way.
- **Local time**: the start of the run is read as the standard time of the weather file. The warm-up uses the first
  hours of the run, not the hours before it.
- **Same files, same load**: the seed changes only the initial state. Dwellings with the same files draw almost the
  same power at the same time; give each its own files for realistic diversity.
- **Children**: batteries, PV or EVs described in the HPXML belong to the dwelling's own load. Do not also add them as children.
- **Cost**: about 0.5 s start-up plus 0.1 s per simulated day at 15 min, or 2 s start-up and 2 s per day at 1 min.
- **Python**: OCHRE imports tkinter, which many system Pythons lack, so the environment uses a Python managed by uv.
