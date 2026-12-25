# hems

Home energy management: reads the `state` of every observable device of a home and commands its storages.

**Library.** The optimisation is a linear program stated in [CVXPY](https://www.cvxpy.org) and solved by [HiGHS](https://highs.dev).
It is compiled once per process and shape; each home only changes the numbers. The rule `self_consumption` is a few lines of arithmetic and needs no solver.

## Config

| Key | Meaning |
|---|---|
| `controls` | ids of the storages to command, required; must list every storage of the home |
| `strategy` | `mpc` (default) or `self_consumption` |
| `horizon` | how far `mpc` looks ahead, default `24h` |
| `tariff` | series with the column `import_price` in EUR/kWh |
| `import_price_eur_per_kwh` | constant import price, instead of `tariff` |
| `export_price_eur_per_kwh` | constant feed-in payment, required by `mpc` |
| `max_import` | power the home should not exceed, `mpc` only |

`mpc` needs exactly one of the two import prices. `self_consumption` ignores prices and `max_import`, so both strategies can be compared by changing one key.
It uses only the current step, so `horizon` does not count and the series need not reach past the end of the run.

## mpc

In every step the controller minimises import cost minus export revenue over the horizon and applies the first step.
The uncontrolled load is the sum of all forecasts. The storages follow their energy balance with charge and discharge efficiency, and stay inside their power and energy limits.
In the first step a storage can do what its `state` announces for it; in the later ones its rated power, as far as the planned energy allows. So an empty battery is charged in time for a peak.

- **Energy left at the end** is worth its discharge efficiency times the average import price of the horizon (never less than zero). A rule such as "end as full as you started" would block the use of a battery before a dark day.
- **Equally cheap plans** are separated by weights of 0.0001 EUR/kWh: little cycling, little exchange with the grid, and that rather now than later. At a constant price this makes `mpc` behave exactly like `self_consumption`.
- **`max_import` is soft**: exceeding it costs 10 EUR/kWh in the optimisation (not in the reported cost), so a limit that cannot be kept is exceeded as little as possible.
- **Energy slightly outside the limits** of a storage is accepted as it is; the plan does not move it further out.

Results per step: `<id>/setpoint_w`, `planned_grid_w` (exchange with the grid expected for this step) and, for `mpc`, `planned_import_wh` and `planned_cost_eur` over the horizon.
The recorded cost is a forecast. Adding it up over steps counts hours repeatedly; compute the bill from the home's metered power and the tariff.

## Limits

- Two situations are not linear. Exact treatment needs binary variables, which took HiGHS 0.1 s to several seconds per home and step, so they are simplified. The plan is always feasible but can miss a small gain:
  - Import cheaper than export: such a step gets one price, that of the direction the uncontrolled load has.
  - Consuming earns money (a negative price): a linear program would charge and discharge at once to waste energy. Such steps are fixed to the stronger direction and the program is solved again until none is left.
- Forecasts are taken as exact. The export price is constant.
- A storage must accept a power set point; heat pumps and other flexible loads cannot be controlled.
