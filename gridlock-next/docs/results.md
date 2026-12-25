# Results

Every run has a directory `runs/<name>_<time>_<random>/`:

| File | Content |
|---|---|
| `results.parquet` | everything the simulators reported: `time`, `instance`, `quantity`, `value` |
| `run.json` | status, git commit, times, simulator versions, and the machines if there were several |
| `experiment.yaml` | the experiment as it was |
| `logs/` | one log per process |
| `spec/`, `nets/`, `series/`, `files/` | the inputs of the processes |
| `results/` | what each process sent, one CSV each, written while the run is going |

Power is positive when drawn from the grid; PV is negative. Values hold for the step that begins at `time`.
Units are part of a quantity's name: `p_w`, `q_var`, `vm_pu`, `room_temperature_c`.

## In a database

Set the address of a PostgreSQL database in the environment or in `.env`:

```bash
GRIDLOCK_DATABASE_URL=postgresql://user:password@localhost:5432/results
```

From then on every `gridlock run` streams its results there, a few seconds behind the simulation. With the TimescaleDB extension enabled in the database, the table becomes a hypertable.
An empty value turns it off for one run: `GRIDLOCK_DATABASE_URL= gridlock run ...`.

```sql
SELECT * FROM gridlock.run;                       -- one row per run: status, experiment, run.json
SELECT time, value FROM gridlock.result
WHERE run = 'homes_20260115_101500_3fa2c1' AND instance = 'street' AND quantity = 'p_w' ORDER BY time;
```

`time` is the simulated time, without a time zone. In Grafana set the dashboard's time range to the simulated days.

- The database cannot slow down or break the simulation. If it is not reachable at the start, the run does not start; if it goes away later, streaming waits and starts the run's rows over once it is back.
- When a run ends, `gridlock` sends the rest. If the database makes no progress for a minute, the command fails with an error. The files are complete then, and `gridlock export RUN_DIR` repeats the export.
- The random end of the name keeps runs of several computers apart.
- Failed and aborted runs keep the rows they had, and `gridlock export` works for them too. `gridlock.run.status` is `completed` only once all rows are there, so filter with it.
- Exporting a run again replaces it. While its own `gridlock run` is still sending, the export is refused.

Measured with 1000 homes (4101 simulated instances, 523,320 rows, one minute): no difference in run time.
