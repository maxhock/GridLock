# Several machines

A run can spread its processes over SSH hosts or the nodes of a SLURM job. The results are the same, to the last bit, as on one computer.

First split the work: by default there is one process per simulator type and grid level, so more machines than that have nothing to do. `processes` splits the slow types:

```yaml
processes: {hems: 8, grid: 4}
machines: slurm
```

`gridlock` deals the processes out to the machines in turn; `run.json` lists which one ran where.
Every exchange inside a step now crosses the network, typically five to ten times per step, so several machines pay off when the simulators compute long, not when they talk much.

## SLURM

```yaml
machines: slurm
```

Prepare on the login node, where there is internet access, then submit. If the compute nodes cannot reach InfDB, give its grids a `version`; without one, every run asks the database for the newest.

```bash
uv run gridlock check experiments/big.yaml     # creates the environments, fetches InfDB data
sbatch job.sh
```

```bash
#!/bin/bash
#SBATCH --nodes=4
#SBATCH --exclusive
#SBATCH --time=02:00:00
#SBATCH --signal=B:TERM@60          # stop in order one minute before the time is up
exec .venv/bin/gridlock run experiments/big.yaml
```

The core runs on the first node and starts each process with `srun`. The repository and the run directory must be on a disk all nodes share.
`exec` matters: without it the signal, or `scancel --batch`, reaches only the shell.

## SSH

```yaml
machines:
  via: ssh
  hosts: [here, sim1, me@sim2]      # names as for the command ssh; `here` is this computer
  ports: 23000-23099                # optional, for firewalls
```

- `ssh sim1` must work without a password. Keys, users and jump hosts come from `~/.ssh/config`.
- A host needs Linux or macOS, [uv](https://docs.astral.sh/uv/), and internet access the first time it runs a simulator. No disk is shared.
- The shell there must print nothing when it starts for a command, so keep `~/.bashrc` silent for non-interactive shells.
- GridLock copies the simulators and the run's inputs to `~/.gridlock` on the host (`directory`, a path like `~/folder` or `/disk/folder`, changes that). The inputs are removed after the run; the simulators in `~/.gridlock/code` stay for the next one and may be deleted at any time.

## Network

HELICS connects the machines directly, in both directions, not through the SSH connection:

- the core listens on two TCP ports, each process on one more. `ports` sets the range they are taken from; a run needs two plus the number of processes. Without it they are anywhere in 12000-31999.
- `address` is the core's IPv4 address as the machines see it. GridLock finds it by itself, unless there is address translation or a jump host in between.

Before a run starts, every machine is tested in both directions with every port of the run. The error names a port that is taken, or the ports to open.
**HELICS neither encrypts nor checks who connects. Use it only in a network you trust.** Runs on one computer listen on that computer only.

## When something fails

Any process that fails stops the whole run, on all machines, and its log is shown.
A machine that disappears is noticed after about 40 seconds. If the core itself is killed, the processes on all machines end within seconds; only the copied inputs remain in `~/.gridlock/runs`.

## What was tested

- SSH: a core and two hosts with separate network stacks and disks, on one physical computer, with a real SSH server. Tried: a killed process, a killed core, a disconnected host, a blocked firewall.
- SLURM 23.11: a cluster of two nodes on the same computer. Tried: a killed process, `scancel` with and without `--batch`.
- Not tested: machines that are really apart, so also no real network delay; a shared network disk; a production cluster; macOS; a core on Windows.
