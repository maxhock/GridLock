# GridLock (next)

Co-simulation of power grids, from high-voltage nodes down to single homes and their energy management.
One YAML file describes a run. GridLock fetches the grids, starts every simulator in its own Python environment, couples them through [HELICS](https://helics.org), and writes one table of results.

This folder is a new implementation, independent of the code in the rest of the repository.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and nothing else: no Docker, no database, no Python installation.
Tested on Linux; Windows and macOS are untested.

```bash
cd gridlock-next
uv run gridlock run experiments/local-grid.yaml
```

The first run downloads the simulators it uses; after that a day with 13 homes takes about ten seconds.
The results are in `results.parquet` in the run's folder, with the columns `time`, `instance`, `quantity`, `value`.
To plot them, start Python with `uv run --with matplotlib python`:

```python
import matplotlib.pyplot as plt
import pandas as pd
results = pd.read_parquet("runs/local-grid_.../results.parquet")
results.query("quantity == 'p_w'").pivot(index="time", columns="instance", values="value").plot()
plt.show()
```

| Command | What it does |
|---|---|
| `gridlock run EXPERIMENT` | simulate; `--timeout S` gives up after S seconds |
| `gridlock check EXPERIMENT` | list every problem the core can find without running, and create the environments a run needs |
| `gridlock plan EXPERIMENT` | show the instances and processes an experiment expands to |
| `gridlock simulators` | every simulator with every config key, its unit and default |
| `gridlock sync [TYPE...]` | create the simulators' environments now, for example before going offline |
| `gridlock infdb POSTCODE` | list the grids InfDB has for a postcode |
| `gridlock summary RUN_DIR` | key figures of a run |
| `gridlock export RUN_DIR...` | write finished runs into the results database |

## Experiments

An experiment is a tree. Children are placed on the *loads* of the grid above them; a grid can be such a child too.

```yaml
name: my-street
start: "2023-05-15T00:00"
duration: 24h
step: 15min

federation:
  id: street
  type: grid
  config: {file: grids/lv_rural_20kv.json}
  children:
    - id: home
      type: load
      placement: [0, 4]                # one home on each of these loads
      config: {profile: households/family_2023.csv}
      children:
        - {id: battery, type: battery, config: {capacity: 8 kWh, power: 4 kW}}
        - {id: hems, type: hems, config: {controls: [battery], strategy: self_consumption}}
    - id: neighbour
      type: load
      placement: fill                  # every load nobody else has claimed
      config: {standard_profile: h0_dyn, annual_energy: 3500 kWh}
```

| Example | Shows |
|---|---|
| [`local-grid`](experiments/local-grid.yaml) | start here: one LV grid, two homes with PV, battery and HEMS |
| [`homes`](experiments/homes.yaml) | heated buildings with heat pumps on two cold days |
| [`hv-mv-lv`](experiments/hv-mv-lv.yaml) | three grid levels, 110 kV to 0.4 kV |
| [`district-files`](experiments/district-files.yaml) | a folder with one net per station |
| [`dwelling`](experiments/dwelling.yaml) | one home in full detail with OCHRE |
| [`infdb`](experiments/infdb.yaml) | a synthetic grid and its buildings from InfDB |

[docs/experiments.md](docs/experiments.md) explains every key.

## Simulators

| Type | Open-source simulator | Models |
|---|---|---|
| [`grid`](simulators/pandapower_grid) | pandapower | AC power flow of one grid level |
| [`load`](simulators/profile_load) | demandlib | measured profile, or BDEW standard load profile |
| [`house`](simulators/house) | EnergySim | heated building with heat pump and cooling |
| [`dwelling`](simulators/ochre_dwelling) | OCHRE | residential building with all its appliances |
| [`pv`](simulators/pv) | pvlib | photovoltaic system |
| [`battery`](simulators/battery) | SimSES | home battery with converter |
| [`hems`](simulators/hems) | CVXPY and HiGHS | model-predictive or rule-based energy management |

Each is a folder in `simulators/` with its own Python version, dependencies and lock file.
To add one, copy the folder of a similar simulator, for example [`battery`](simulators/battery), and change:

1. `simulator.yaml`: the type, what it needs and offers.
2. `src/`: the model class.
3. `pyproject.toml`: its name and libraries. Keep the `gridlock-sdk` source. Then run `uv lock` in the folder.

`gridlock simulators` shows it at once; no other code changes. [docs/architecture.md](docs/architecture.md) has the contract.

## Several machines and a results database

- `machines: slurm`, or a list of SSH hosts, spreads a run over several machines. See [docs/machines.md](docs/machines.md).
- With `GRIDLOCK_DATABASE_URL` set, results stream into PostgreSQL or TimescaleDB while a run is going. See [docs/results.md](docs/results.md).

## Development

```bash
uv run pytest                    # the core with toy simulators, 25 s
uv run pytest -m e2e             # the real simulators, 3 min
(cd simulators/pv && uv run pytest)   # one simulator; the same for sdk/ and tools/
uv run ruff check . && uv run ruff format --check . && uv run mypy src
```

[docs/architecture.md](docs/architecture.md) is the contract between the parts, [docs/decisions.md](docs/decisions.md) says why they are built like this.
Private grids and experiments go into `data/private/` and `experiments/private/`, which git ignores.
