# ochre-house federate

A Gridlock house backed by an OCHRE `Dwelling`, stepped externally once per
Gridlock timestep.

The Dwelling is built from three files the experiment names for each house:
`hpxml` (the building), `schedule` (occupants and loads) and `weather`
(an EPW, or a CSV in the `house` federate's `exogenous_data` shape). composegen
stores them in the CST metadata store; `main.py` writes them to a scratch
directory and hands the paths to OCHRE. See
[`docs/experiment-reference.md`](../../docs/experiment-reference.md) for the keys,
and `config/experiment-ochre-house.yml` for an example next to a `house`.

Each step the federate publishes `active_power`, `reactive_power` and a `state` JSON
in the same envelope as the `house` federate's, so the two can be compared from the
results DB.

`data/input/ochre/house-example.xml` is the reference building: the detailed counterpart
to the `house` federate's simple one, small enough to read. It is the file the
tests run against, and what a building derived from INF-DB data should be
checked against.

PV is optional and not part of the HPXML (OCHRE 0.9.2 does not read it from there):
set `pv_capacity_kw` on the house in the experiment YAML and the federate adds a
south-facing array tilted 30 degrees, like the `house` federate's default one. It is
published as `loads_w.pv_generation` (positive watts, as the `house` does) and is
already netted into the total power.

## A house from one R and one C

Instead of `hpxml`, a house can give `rc:` with the resistance (K/W), the capacitance
(J/K) and the volume (m3) of its building, as InfDB's ro-heat has them per building:

```yaml
rc:
  resistance_k_per_w: 0.005
  capacitance_j_per_k: 30000000   # YAML reads 3e7 as text, so write the digits
  volume_m3: 400
  heating_capacity_w: 8000        # optional, the heat pump size; default 10 kW
  setpoint_c: 20                  # optional, the heating setpoint
```

composegen then builds the HPXML of an equivalent cube (`rc_cube.py`) and stores it with
the Dwelling arguments the cube needs (the capacity and linear radiation), and this
federate passes them on. Why the cube is built the way it is, and how well it matches
R and C, is in the docstring of `rc_cube.py` and the tests next to it
(`test_rc_cube.py`, `test_rc_cube_time.py`). `config/experiment-ochre-rc.yml` is an example.
The cube is heated by an air-to-air heat pump (10 kW, a standard three-phase unit of a
German house, unless `heating_capacity_w` says otherwise), because every house needs some
heating system and a heat pump is the case we build for first. A house with another system is not covered
by `rc:` yet. OCHRE itself has electric furnaces, boilers and baseboards, gas furnaces and boilers,
but no district heating, and oil only for some appliances; those would need another heating block in
the HPXML (`rc_cube_template.xml`) and a setting to choose it.
`rc` and `hpxml` cannot be used together. A capacitance below what the cube's own walls
hold (about 26 kJ/K per m2 of envelope) is refused when composegen validates the YAML.

## Why runs start in 2018 and CSV weather may not contain 29 February

OCHRE reads weather and schedules as one annual table of exactly 365 days
(`ochre/utils/schedule.py:set_annual_index`). It derives the time resolution from the
row count (8760 hours, 525,600 minutes) and raises `Cannot parse data for a leap
year.` when the start year has 366 days. I found no stated reason in OCHRE's docs; it
follows from its inputs being typical-year data (ResStock, EnergyPlus-style) that is
always 365 days long. For an `.epw` with 8784 rows OCHRE drops 29 February itself.

For this federate that means two things:

- The Dwelling starts in `SIM_YEAR = 2018`, whatever year the dataset is from. Whole
  years are shifted, so the calendar date and the dataset's order are kept. 2018 starts
  on a Monday, like 2024 (the year of `sample_data.csv`), so the weekday pattern of the
  schedule stays aligned.
- A CSV weather file with a 29 February is rejected with an error instead of being
  trimmed like an `.epw`, so a run never silently drops a day of data. Delete the day
  from the dataset, or use another year.

Not done yet: the equipment (PV, battery, heat pump, HEMS) is not split into
subfederates, and the building is not derived from INF-DB data.
