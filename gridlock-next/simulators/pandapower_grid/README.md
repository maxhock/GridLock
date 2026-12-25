# pandapower grid

One grid level as a symmetric AC power flow. The physics is [pandapower](https://www.pandapower.org) 3.5.6:
its element models, Newton-Raphson solver and controllers, accelerated by numba and, for nets with one slack, lightsim2grid.

## Use

```yaml
type: grid
config:
  network: create_kerber_dorfnetz   # or file: my_net.json / my_net.xlsx, or infdb: ...
  record_lines: true                # optional, default false: loading of every line
```

`network` is any function of `pandapower.networks` that needs no arguments. Networks that draw cable types at random are seeded by their name.

## What `prepare` changes

Only co-simulated instances drive the grid, so before the run

- the power of all loads, sgens, storages, generators, motors, wards, xwards, DC lines and asymmetric elements is set to zero, with a warning that says how much was removed. Generators keep regulating their voltage;
- load `scaling` becomes 1 and the ZIP shares 0: an instance publishes what its load really draws, and scaling or a voltage dependence would count a second time;
- pandapower controllers that set power or replay a profile are disabled. Tap changer and shunt controllers stay;
- loads that are out of service or not connected to a slack are left out of the answer, with a warning, so nothing can be placed on them.

A net is refused if it cannot be read, has no `ext_grid` in service, uses a generator as slack, or has no solution without load.

## Results

Besides the ports (`p_w`, `q_var`, `load_<i>/vm_pu`), every step records `load_<i>/vm_pu` of all other supplied loads,
`losses_w` (lines, transformers, impedances), `max_line_loading_percent`, `max_trafo_loading_percent`,
`line_<i>/loading_percent` with `record_lines`, and `trafo_<i>/tap_pos` if the net has controllers.

`p_w` and `q_var` are the sum over all `ext_grid`s.

## Solving

- Every solve starts from the net's no-load solution, never from the previous result, so equal inputs give bitwise equal outputs.
- The admittance matrix is kept between solves and the result tables are filled only once per step. This uses pandapower's `recycle` and
  `only_v_results`, which it built for time series, and reads its internal `_ppc`. The pandapower version is pinned for that reason; `tests/test_model.py` compares with a plain `runpp`.
- Nets with controllers, DC elements, SVC, SSC or TCSC take the full `runpp`. A tap position is state: each solve starts from the position at the
  end of the last step, and `end_step` commits the new one.

Measured on the 116-bus Kerber village net with 100 instances in one process: about 1.6 ms per solve (a plain `runpp` takes 20 ms),
5 ms per `end_step`, 1 MB per instance (copies of one net file) on top of 265 MB for the libraries.

## Limits

- Balanced three-phase only. pandapower's asymmetric elements are accepted but carry no power.
- Tap changers act within a step without delay. They move in discrete steps, so a coupled step in which a tap position and the
  load below it keep changing each other does not settle and ends the run at `max_rounds`.
- Controllers written for one net must be importable here to be loaded.
