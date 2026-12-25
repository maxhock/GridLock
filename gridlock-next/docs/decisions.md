# Decisions

Why the new GridLock is built the way it is. The format is that of [`docs/decision-log.md`](../../docs/decision-log.md): change an entry together with the code, and never renumber.

### D1: Processes in locked uv environments, not containers

**Decision.** Every simulator is a folder with its own Python version and lock file. The core creates the environment with `uv` and starts one process per simulator type and grid level.

**Why.** Isolation is needed because the simulators' dependencies contradict each other; a container is one way to get it, not the only one. Environments need no daemon or root rights, which matters on SLURM clusters, start in milliseconds, and a stack trace is a file away. Hosting many instances in one process keeps memory low: 1000 homes with PV, battery and HEMS on 100 grids take 1.7 GB in total.

**Rejected.** Docker images, which need Docker on every machine and cannot be started inside most SLURM jobs. One process per instance, which pays for importing the simulator every time.

### D2: HELICS couples the processes, without the CoSim Toolbox

**Decision.** Processes exchange values through HELICS only. The CoSim Toolbox is not used.

**Why.** Runs must span several machines, which HELICS does. The toolbox adds a metadata database and its own way to write Docker Compose files, both of which this design has no use for; the results database (D7) is what was missed from it.

**Rejected.** A messaging layer of our own: less to install, but HELICS has solved the start, end and failure of distributed runs. The toolbox: the maintainer chose to leave it out.

### D3: Lockstep rounds instead of HELICS iteration

**Decision.** Inside a step all processes exchange values in rounds, one microsecond of HELICS time each, until a round in which nobody published. The broker runs with `--globaltime`.

**Why.** Every grid level agrees with the ones above and below in every step, and results are identical between runs, on any number of processes and machines. A coupled HV/MV/LV run differs from one merged pandapower net by at most 6e-7 pu.
With HELICS' default time coordination, waiting processes keep exchanging requests; each burned a quarter to half a core. Global time costs almost nothing while waiting.

**Rejected.** `ITERATE_IF_NEEDED`, which moved on before all inputs of the current time had arrived. Event-driven re-granting, which ended up to half of the steps before they had settled. A fixed order with one step of delay per grid level, as in the old software.

### D4: Children sit on loads, never on buses

**Decision.** `placement` is an index in the parent's load table. A net's own loads and generators are set to zero.

**Why.** A load is the one element that every source of nets has for each customer, and InfDB describes buildings by load. Power that is in the net but in no node of the experiment would silently add to the simulated one.

### D5: The core imports no simulator and knows none by name

**Decision.** A `simulator.yaml` says what a simulator is, needs and offers; the core derives all wiring from roles.

**Why.** Adding a simulator changes no core code, and an experiment can be checked with all problems at once before anything starts, except for what only a model can judge.

### D6: The run's clock is UTC+1

**Decision.** Times are German standard time without daylight saving. CSV files are taken as they are; InfDB series, stored in UTC, are shifted.

**Why.** Metering in Germany counts this way, and a day always has 96 quarter hours. A clock with daylight saving would have a gap and a repeated hour. Before this rule InfDB series were an hour off. BDEW standard load profiles are defined in legal time, so the `load` simulator looks them up an hour earlier on the clock in summer.

### D7: Results are files; the core copies them into the database while they grow

**Decision.** Each process sends its results to the core, which writes one CSV per process and merges them into Parquet. If a results database is configured, a thread of the core follows the CSV files and sends new rows every two seconds.

**Why.** The database can be slow or absent without harm to the run, and simulators need no access to it. After a lost connection nobody can tell whether the last rows arrived, so a run's rows are then sent again from the start. No cost was measurable with 1000 homes. The end of a run waits for the database only while it makes progress. The connection holds a lock on the run, because an export beside it would double rows, and the status is written after the last row.

**Rejected.** Simulators that write to the database themselves, which ties every run and every machine to it. Export only after the run, which shows nothing while it is going.

### D8: A process is a local child wherever it runs

**Decision.** Processes on other machines are started through `ssh` or `srun`. Results come back on stdout, the log on stderr, and a process ends when its stdin closes.

**Why.** Supervision, exit codes, logs and live results work the same way for one computer, SSH and SLURM. If the core or the connection dies, stdin closes and nothing is left running.

**Rejected.** An agent on every machine that receives jobs: more to install, secure and keep alive. Result files on each machine, collected afterwards: nothing to see while running, and lost with the machine.

### D9: HELICS' `zmq` transport with explicit addresses and ports

**Decision.** Each process gets the broker's address and its own port on the command line and announces the address of the interface that leads to the broker. Both directions are tested before a run on several machines.

**Why.** Left to itself, HELICS announces an address that works on one machine only, and everybody then waits for ever. Known ports can be opened in a firewall.

**Rejected.** `zmq_ss` and `tcp_ss`, which need a single port: in stress tests `zmq_ss` hung with many keys, and `tcp_ss` stalled or lost its connection with messages of 30 kB and 200 kB, which long forecasts reach.

### D10: Files a run needs are copied into its directory

**Decision.** Paths in a spec are relative to the run directory, which holds a copy of every input.

**Why.** The directory can be sent to another machine as it is, and stays a complete record when the original files change.
