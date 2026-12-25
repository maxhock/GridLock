# Architecture and contracts

GridLock couples independent open-source simulators into one simulation of a power
system, from HV nodes down to single homes and their energy management.
This file is the contract between the parts. Code that disagrees with it is a bug in one of the two.

## Parts

```
experiments/*.yaml ──► gridlock (core) ──► runs/<name>_<time>_<random>/ ──► one OS process per simulator
                        plan, fetch, wire      spec/*.json, nets/, series/     each in its own uv environment
```

| Part | Directory | Python environment | Knows about |
|---|---|---|---|
| core | `src/gridlock` | root `pyproject.toml` | experiments, manifests, placement, wiring, InfDB, processes, results. **Imports no simulator.** |
| SDK | `sdk/` | installed into every simulator | HELICS, the round protocol, recording |
| simulators | `simulators/<dir>/` | own `pyproject.toml` + `uv.lock` + Python version | their own domain library only |

A simulator is a folder with a `simulator.yaml` manifest. The core discovers it; adding one changes no core code.
Nothing needs a container: an environment is a locked `uv` venv, created on first use.

## Vocabulary

- **node**: an entry of the experiment tree. **instance**: a node after placement expansion, named by its path, `mv/lv_3/house_4/battery`.
- **role** (in the manifest): `grid`, `device` or `controller`.
- **site**: a device that may have children (`accepts_children: true`), e.g. a house. Its children sit on the same grid load.
- **process**: hosts many instances of one simulator type and is exactly one HELICS federate.
- **step**: one interval `[t, t + step)`. **round**: one exchange inside a step.

Sign convention everywhere: positive power is drawn from the grid (load convention). PV publishes negative values.
Units are in the port name: `p_w`, `q_var`, `vm_pu`, `setpoint_w`.

## Time: steps and rounds

All values published in a step hold for the whole interval `[t, t + step)`.
Inside a step the processes exchange values in lockstep rounds until nobody has anything new to say:

1. `begin_step` of every instance runs once. The outputs it returns are published in round 0.
2. In every round, an instance whose *waited-for* inputs have all arrived in this step, and which has new inputs
   (or has not been solved yet in this step), is solved. Outputs that moved by more than their tolerance are published.
3. Each process publishes an `active` flag saying whether it published anything in this round. Everybody sees everybody's flag one round later, so
   all processes take the same decision without a coordinator: a round in which nobody published ends the step.
4. `end_step` of every instance runs once; state is committed and results are recorded.

Round `r` of a step is HELICS time `t + r µs`, requested uninterruptibly.
The scheme is bulk-synchronous, so results do not depend on scheduling and are bit-identical between runs.
There is no lag between grid levels: LV power and MV voltage agree within tolerance in every step.

The broker runs with `--globaltime`: it alone grants a round, once every process has asked for it. Values and grants take the same
way through the broker, so every value of a round has arrived when the next one begins. With HELICS' default coordination the waiting
processes keep exchanging time requests and burn a third of a core each.

A step fails the run when it needs more than `max_rounds` rounds, or when it settles while an instance still waits for an input.

HELICS' own iteration (`ITERATE_IF_NEEDED`) and event-driven re-granting were measured and rejected: both let a federate move on
before all updates of the current time had reached it (decision D3 in `docs/decisions.md`).

The run's clock is German standard time, UTC+1 without daylight saving. The core only compares naive times and never shifts a CSV; it shifts
InfDB series, which are stored in UTC. A run elsewhere sets `timezone` on its `pv` nodes. A step lasts at least 1 s.

## Wiring (derived by the core from roles)

Every node placed on a load drives one load. Key = `<instance path>/<port>`; federates never build keys, they get them in their spec.

| Role | Output ports | Input ports |
|---|---|---|
| grid | `load_<i>/vm_pu` for each load that has an instance reading it; `p_w`, `q_var` = its slack draw (root and nested alike) | `load_<i>/p_w`, `load_<i>/q_var` (waited; numeric sum over all sources on that load); nested only: `slack/vm_pu` (not waited) |
| device | `p_w`, `q_var`; `state` (json) if a controller in the same site reads it | `vm_pu` (not waited) if the manifest says `reads_voltage: true`; `setpoint_w` (waited) if a controller controls it |
| controller | `<child id>/setpoint_w` per controlled device | `<child id>/state` (waited) for every observable device in the site including the site itself, whose id is `site` |

A controller must be a child of a site. It observes every observable sibling and the site, and controls the siblings listed in the config field of kind `siblings`.
The devices beside it cannot have children, which it would not see.

### `state` messages (json)

Published from `begin_step`, so they never depend on a set point.

```json
{"kind": "forecast", "forecast_w": [430.0, 410.0]}
{"kind": "storage", "energy_wh": 2500.0, "min_energy_wh": 500.0, "max_energy_wh": 5000.0,
 "max_charge_w": 5000.0, "max_discharge_w": 1200.0, "rated_charge_w": 5000.0, "rated_discharge_w": 5000.0,
 "charge_efficiency": 0.95, "discharge_efficiency": 0.95}
```

`forecast_w` has `forecast_steps` entries; entry 0 is the current step. `forecast_steps` is the longest horizon of any controller in the site, 0 without one.
`max_charge_w` and `max_discharge_w` are what the storage can do in exactly this step, 0 when it is full or empty. `rated_*` are its limits in any later step, apart from the energy it holds then.
A controller that plans ahead must use the rated powers from the second step on, or it never charges an empty storage.
A storage reads `setpoint_w` > 0 as charging, clips it to what it can do, and publishes what it really does as `p_w`.

## Simulator manifest: `simulators/<dir>/simulator.yaml`

```yaml
type: battery                       # the `type` used in experiments, unique
summary: Home battery ...
engine: SimSES 2.1.1                # the open-source simulator behind it, for docs and provenance
role: device                        # grid | device | controller
model: gridlock_battery:Battery     # module:class, a gridlock_sdk.Model
accepts_children: false             # device only: is it a site?
observable: true                    # publishes `state`
controllable: true                  # reads `setpoint_w`
reads_voltage: false
prepare: null                       # grid only: module run as `python -m <module> request.json response.json`
config:                             # every key an experiment may set; anything else is refused
  capacity: {kind: quantity, unit: Wh, required: true, min: 0, help: energy from empty to full}
one_of: [[profile, standard_profile]]   # optional: exactly one key of each group must be set
requires: {standard_profile: [annual_energy]}   # optional: setting a key demands others
when:                               # optional: rules for one value of a `choice` field, default included
  strategy:
    mpc:
      requires: [export_price_eur_per_kwh]
      one_of: [[tariff, import_price_eur_per_kwh]]
    self_consumption: {one_step: true}          # looks at the current step only: the horizon is 1 step
order: [[min_soc, initial_soc, max_soc]]        # optional: values, defaults included, must not decrease
```

`one_step` needs a field of kind `horizon`. `order` takes numeric fields of the same unit and skips unset ones.

Config field kinds. Every field may have `required`, `default` and `help`. An unset optional field without default is passed as `null`.

| kind | YAML value | passed to the model as |
|---|---|---|
| `quantity` (`unit`, `min`, `max`, `infdb`) | `"5 kWh"`; a bare number only if `unit` is `dimensionless`; `infdb` if the field names an InfDB attribute (`infdb: annual_electricity`), or `{infdb: {household: 3500 kWh}}`, see InfDB | float in `unit` |
| `number` (`min`, `max`), `integer`, `boolean`, `string` | plain | same |
| `choice` (`choices`) | string | string |
| `duration` | `"24h"`, `"15min"`, or seconds | float seconds |
| `horizon` | duration, a whole multiple of the step (controller only; this drives `forecast_steps`) | int steps |
| `file` | path relative to the experiment's data directory | absolute path string |
| `series` (`columns: {name: {unit: W, required: bool, default: float}}`) | `"file.csv"`, `{file, columns: {name: csv column}, align: calendar\|start}`, or `{infdb: <timeseries name>}` for a field with exactly one required column | not in config; see `context.series` |
| `siblings` | list of sibling ids | list of ids |
| `mapping` | nested mapping, free form | dict |

### Series

The core turns every CSV into a table with exactly one row per step (`steps + max(forecast_steps - 1, 0)` rows, since a forecast begins with the current step; `context.series_steps` in the SDK) in `runs/.../series/`, so a simulator never resamples.
The CSV has a `time` column (ISO 8601, or numbers = seconds after the start of the run). A value holds from its timestamp until the next one, the last for the length of the preceding interval.
A step's value is the time-weighted mean over the step. A CSV that does not cover the run plus the forecast is an error naming both windows.
`align: start` shifts the first timestamp onto the start of the run.

### InfDB

InfDB is a PostgreSQL database, read only by the core (`src/gridlock/infdb/`), before the run, and cached under `cache/infdb/`.
Beside each cached net lies its stamp (`grid_result_id` and the version's `created_at`). A query without `version` downloads the net again when the stamp differs; a pinned version is not checked.

```python
fetch_grids(queries: Sequence[GridQuery], cache: Path) -> list[InfdbGrid]            # pylovo grids of a postcode
fetch_demand(grid: InfdbGrid, loads: Mapping[int, LoadInfo], name: str, window: Window, cache: Path) -> dict[int, DemandSeries]
annual_electricity(grid: InfdbGrid, loads: Mapping[int, LoadInfo], cache: Path, household_wh: float | None = None) -> dict[int, float]   # Wh per load
list_grids(plz: int) -> list[GridSummary]                                            # for `gridlock infdb PLZ`
```

`infdb` as a grid source is `{plz, kcid, bcid, version}` or a list of them; `plz` alone selects every grid of the postcode.
On the root it may resolve to many grids: each becomes a root instance `<id>_<plz>_<kcid>_<bcid>` with its own copy of the subtree.
On a nested grid the query must resolve to exactly one grid per placed load (in the order of the placement list).
A load's `infdb` values belong to the buildings connected at that pandapower load, so they need a grid that came from InfDB.
pylovo ships 0 kWh as the annual consumption of a household, which is refused. `{infdb: {household: 3500 kWh}}` gives the value in the experiment;
the number of households, and the consumption of businesses per floor area, still come from InfDB.

### Grid sources and `prepare`

A grid node's config names exactly one of `file` (pandapower `.json`/`.xlsx`), `network` (a name in `pandapower.networks`) or `infdb`; these three keys belong to the core and are the same for every grid simulator.
The core calls the simulator's `prepare` module once with all nets of the run:

```json
request:  {"nets": {"mv/lv": {"source": {"file": "/abs/lv.xlsx"}, "output": "/abs/run/nets/mv.lv.json"}}}
source is one of {"file": path}, {"network": name}
response: {"nets": {"mv/lv": {"buses": 30, "slacks": [{"bus": 0, "vn_kv": 20.0}],
            "loads": {"4": {"bus": 7, "vn_kv": 0.4, "name": "...", "attributes": {"consumer_vertex": 12}}}}}}
```

`prepare` writes the net the model will load. The model receives its path as config key `net`.
`prepare` prints `INFO preparing <net id>` before each net. The core shows every line that begins with `WARNING `, with the source of that net.
`attributes` carries every extra scalar column of the load table; InfDB demand lookup needs them.
The core refuses a nested net without exactly one slack, or whose slack `vn_kv` differs from the parent load bus (relative tolerance 1e-6).

## Process spec: `runs/<run>/spec/<process>.json`

```json
{
  "process": "battery-0", "type": "battery", "model": "gridlock_battery:Battery",
  "clock": {"start": "2023-01-15T00:00:00", "step_s": 900.0, "steps": 96},
  "max_rounds": 60,
  "peers": ["grid-0", "house-0"],
  "instances": [{
    "name": "lv/house_4/battery",
    "config": {"capacity": 5000.0},
    "files": {},
    "forecast_steps": 96,
    "series": {"profile": "series/ab12.csv"},
    "inputs":  {"setpoint_w": {"type": "double", "wait": true, "sources": ["lv/house_4/hems/battery/setpoint_w"]}},
    "outputs": {"p_w": {"type": "double", "key": "lv/house_4/battery/p_w", "tolerance": 0.1},
                "state": {"type": "json", "key": "lv/house_4/battery/state"}}
  }]
}
```

Paths are relative to the run directory, so that it can be copied to another machine. `files` holds the config values that are paths
(the kind `file`, and a grid's `net`); the model finds them in `config` as absolute paths. Files from elsewhere are copied to `runs/<run>/files/`.

Started as `<env python> -m gridlock_sdk <spec.json> --broker HOST:PORT --port N --exit-with-stdin` with the simulator folder's environment.
Results go to stdout and the log to stderr; whatever a library prints to stdout ends up in the log. The process ends when its stdin closes.
The SDK imports the simulator before HELICS: libhelics carries parts of its own C++ runtime, and JAX and HiGHS crash when loaded after it.
Instances in one process must not feed each other: the core groups by (type, number of grids above the instance) and names the processes
`<type>-<n>`, from the top grid level down. The experiment's `processes: {hems: 3}` splits every such group into up to that many; results stay identical.
`peers` lists every *other* process of the run.

## SDK

See `sdk/src/gridlock_sdk/model.py`. A simulator implements `Model`:

```python
class Model(ABC):
    def __init__(self, context: Context): ...
    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]: return {}   # once; early outputs (state)
    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]: ...            # 1..n times, must not change state
    def end_step(self) -> Mapping[str, float]: return {}                                # once; commit state, extra results
    def close(self) -> None: ...
```

An input that has never been published is absent from `inputs`. Non-finite outputs and unknown or missing output ports fail the run.

## Machines

`src/gridlock/machines/` hides where a process runs. A `Machine` installs simulators and inputs, and starts a process as a *local child*: with
`ssh` and `srun` in between, its streams, exit code and end behave like those of a process here. So supervision, logs and results know nothing about machines.

- `local`: this computer; the broker listens on 127.0.0.1 only.
- `ssh`: copies the simulator folder with the SDK, named by the hash of its content, and the run's inputs. No shared disk.
- `slurm`: the core is inside the job; the disk is shared.

Processes are dealt out in turn. The broker takes the first two ports of a free block, each process the next one.
Processes exchange values through HELICS only; nothing may be added that shares files or memory between them.

## Results

Each process writes a CSV to its stdout, which the core stores as `results/<process>.csv`, with the columns `step,instance,quantity,value`: every numeric output's converged value and whatever `end_step` returned.
The rows of a step arrive when the step ends. With a results database, `export.LiveExport` follows these files (docs/results.md).
After the run the core checks that every file reaches the last step and merges them into `results.parquet` (`time`, `instance`, `quantity`, `value`).

Run directory: `experiment.yaml` (verbatim copy), `run.json` (status, git commit, times, simulator versions), `spec/`, `nets/`, `series/`, `files/`, `logs/<process>.log`, `results/`, `results.parquet`.

## Rules the core adds

- An experiment quantity needs a unit unless the field is dimensionless. In a manifest, a bare `min`, `max` or `default` is in the field's own unit.
- `file`, `series` and `siblings` fields cannot have a default. An unset series field is absent from `context.series` and from `config`.
- The id `site` is reserved inside a site. Grid manifests cannot define `file`, `network`, `infdb`, `folder` or `net`.
- `placement: files` (grids only) puts the net `load_<i>.json|.xlsx` on load `i`, from `config.folder` or the folder named like the parent's file.
- `placement: fill` with no free load left is an error; loads nobody claims stay at 0 W and are listed by `gridlock plan`.
- A bad experiment leaves no run directory. What only a model can judge, such as a battery's power against its cells, fails when the run starts. A failed run keeps its own, with the error in `run.json`.
- Exit codes: 0 completed, 1 failed run, 2 bad experiment, 130 interrupted.

## Failure

Fail loudly, early, and name the thing: validation collects every problem of an experiment before raising; no value is ever substituted silently.
Any process that exits non-zero stops the whole run; the runner prints the tail of its log and exits non-zero.
