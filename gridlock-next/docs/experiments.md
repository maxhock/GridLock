# Experiments

An experiment is one YAML file. `gridlock check FILE` lists every problem in it, `gridlock plan FILE` shows what it expands to, and `gridlock simulators` prints the config keys of every simulator with units and defaults.

## Top level

| Key | | Meaning |
|---|---|---|
| `name` | required | letters, digits, `_` and `-`; run directories start with it |
| `start` | | `"2023-05-15T00:00"`; default 2023-01-01. The clock is German standard time, UTC+1 without daylight saving. Standard load profiles, which follow legal time, are shifted in summer |
| `duration` or `end` | one of them | a length such as `24h`, or a time |
| `step` | required | for example `15min`; at least 1 s |
| `federation` | required | the tree of nodes, a grid at the top |
| `data` | | directory that file names are relative to, itself relative to the experiment; default `gridlock-next/data` |
| `processes` | | `{hems: 4}` spreads the instances of a type over up to that many processes on each grid level; default 1. Changes the speed, never the results |
| `machines` | | see [machines.md](machines.md) |
| `convergence` | | `power_tolerance` (0.1 W), `voltage_tolerance` (1e-6 pu) and `max_rounds` (60) for the exchange inside a step |

Quantities need a unit: `5 kWh`, `4 kW`, `48.14 degree`. Any unit of the right dimension works.

## Nodes

| Key | Meaning |
|---|---|
| `id` | name, unique among its siblings |
| `type` | a simulator: `grid`, `load`, `house`, `dwelling`, `pv`, `battery`, `hems`, or your own |
| `config` | its parameters |
| `placement` | on which loads of the grid above it sits; only for children of a grid |
| `children` | nodes below it |

What may sit where:

- Below a grid: other grids, and devices.
- Below a home (`load`, `house`, `dwelling`): devices and energy management. They share the home's grid connection. A home with a `hems` cannot contain another home with children of its own, which the `hems` would not see.
- Energy management (`hems`) belongs into a home. It sees the forecasts of everything there and commands the storages in `controls`.

### Placement

A placement is an index in the grid's load table.

| Value | Meaning |
|---|---|
| `3` | load 3 |
| `[0, 4]` | an independent copy on each, with everything below it |
| `fill` | every load no sibling claims |
| `files` | grids only: one net per file, see below |

Copies are named after their load: `home` on load 4 becomes `home_4`, its battery `street/home_4/battery`.
A load without a child draws nothing. `gridlock plan` lists such loads, because they look the same as a typing mistake.

## Grids

A grid takes its net from exactly one source:

| Key | Source |
|---|---|
| `file` | a pandapower net, `.json` or `.xlsx` |
| `network` | the name of a function in `pandapower.networks` that needs no arguments |
| `infdb` | InfDB, see below |

Loads, generators and storage that the net already has are set to zero: only the nodes of the experiment draw or feed in power. A warning in the output says how much was removed.

### Grids below grids

A nested grid draws its power, losses included, at its load in the grid above, and gets the voltage there. Both agree within the tolerances in every step.
Its net needs exactly one `ext_grid`, at the same nominal voltage as the load it sits on. The transformer to the lower voltage therefore belongs to the lower grid.

### One file per station

`placement: files` puts the net `load_<i>.json` or `load_<i>.xlsx` on load `i` for every such file in a folder. The folder is named like the parent's file, `district.json` and `district/`, or given with `config: {folder: ...}`.

## Time series

Weather, profiles and prices are CSV files with a column `time`: ISO times, or seconds since the start of the run.

```yaml
weather: weather/munich.csv                          # columns named like the simulator's
profile: {file: meter.csv, columns: {power_w: P_total}}   # other column names
profile: {file: week.csv, align: start}              # let the first row fall on the start of the run
```

A value holds from its time until the next one; a step gets the mean over its length.
A file must cover the whole run. With a HEMS that plans ahead (`mpc`) in the same home, it must also cover the horizon of the last step: 23 h more for 24 h in hourly steps. Otherwise the experiment is refused, with both time windows in the message.

## InfDB

Access is configured in the environment or in `.env`, see [`.env.example`](../.env.example). Downloads are cached in `cache/infdb/`.
Without a `version`, every run asks the database for the newest one and fetches again what has changed. With a `version` (in quotes), a run works from the cache without the database, and is not checked against it; delete the cache to fetch again.

```yaml
type: grid
config:
  infdb: {plz: 91359, kcid: 1, bcid: 4}     # one grid
  # infdb: {plz: 91359}                     # every grid of the postcode, each a root of its own
  # infdb: [{plz: 91359, kcid: 1, bcid: 4}, {plz: 91359, kcid: 1, bcid: 5}]   # several
  # version: "1"                            # default: the newest
children:
  - id: building
    type: load
    placement: fill
    config:
      standard_profile: h0_dyn
      annual_energy: {infdb: {household: 3500 kWh}}   # of the buildings at each load
```

`gridlock infdb 91359` lists the grids of a postcode.

**Demand time series.** `{infdb: <name>}` in place of a CSV file takes the series with this name of the buildings at each load, from the tables `entise_ts_metadata` and `entise_ts_data` in the schema `INFDB_TIMESERIES_SCHEMA`:

```yaml
profile: {infdb: my_series_name}
```

InfDB's public code only writes *heat* demand there. For electricity it knows how many households a building has and what businesses use per floor area; `annual_energy: infdb` scales a standard profile with that. pylovo stores 0 kWh for a household, so give the value as above.

This was tested against a PostgreSQL server with InfDB's tables, not against a real InfDB.

## Coming from the old format

| Old | New |
|---|---|
| `class` | `type` |
| `sub_federates` | `children` |
| `config.layout` | `config.file` |
| `config.location` | `config.infdb` |
| `placement: filename` | `placement: files` |
| `time_step`, seconds | `step`, a duration |
| `end_time` and `duration` | `start` and `duration`, or `start` and `end` |
| CSV column `timestamp` | `time`; for Unix seconds also `align: start` |
| CSV columns `base_load`, `reactive_power` | `power_w`, `reactive_power_var`, or `columns: {power_w: base_load}` |
| PV and battery inside the house simulator | simulators of their own |
| containers, MongoDB | processes, files in the run directory |

Old nets work, also those `tools/make_lv_variant.py` of the old software has moved to another voltage.
Old experiment files do not run unchanged; the config keys of the simulators differ as well.
