# battery

A home battery: lithium iron phosphate cells behind an AC/DC converter, following a power set point from a controller.

The physics comes from [SimSES](https://github.com/tum-ees/simses) 2.1.1 (TUM, BSD-3-Clause).
Its `Battery` solves an equivalent circuit (open-circuit voltage, hysteresis, internal resistance over state of charge, from measurements of a Sony/Murata US26650FTC1 cell) within the current, voltage and state-of-charge limits.
Its `Converter` with `FixedEfficiency` turns AC into DC power.
This folder only sizes the pack, tries steps on a copy of the SimSES state, and translates to GridLock's ports.

OCHRE 0.9.2 was tried as well and works, but every `update` advances its own clock and state, and importing it takes about 315 MB of memory (SimSES: 82 MB).
Its published dependencies also did not import as installed (NumPy 1 with a pyarrow that needs NumPy 2, and tkinter).

## Config

| key | default | meaning |
|---|---|---|
| `capacity` | required | energy stored between 0 and 100 % state of charge, at rest; usable is the part between `min_soc` and `max_soc` |
| `power` | required | rated AC power, both directions |
| `efficiency` | 0.96 | one-way efficiency of the converter; the cells lose up to about 5 % more each way, growing with power |
| `initial_soc`, `min_soc`, `max_soc` | 0.5, 0.1, 1.0 | state of charge |

The cells charge with at most 1 C, so `power` can be about 1.1 times `capacity` per hour. More is refused.

## Ports and results

- `p_w` is what the battery really draws (positive = charging); `q_var` is 0.
- `state` announces the power limits SimSES yields for exactly this step, so a set point within them is achieved.
  The rated powers beside them hold for later steps, when the stored energy may be another.
  Its efficiencies are those at rated power and medium charge, converter and cells together: the worst case, since the cells lose less below rated power.
- Recorded at the end of each step: `soc`, `energy_wh`, `loss_w` (converter and cells).
- Without a wired `setpoint_w` the battery idles.

## Limits

- SimSES holds the cell voltage of the start of a step for the whole step. The change of `energy_wh` therefore deviates from `p_w - loss_w`, on balance in the battery's favour. With random powers up to 1 C the deviation was 0.06 % of the energy moved at 1 min steps, 0.6 % at 15 min and 2.6 % at 1 h; at most 0.2 C it was 0.13 % at 15 min.
- The cells stay at 25 °C and do not age. SimSES has models for both; they are not wired up here.
- No self-discharge and no standby consumption: SimSES 2.1.1 does not simulate them for this cell and converter.
- A pack is 16 cells in series and a fractional number of strings, which scales the cell to any capacity.
- SimSES adds the hysteresis voltage with the same sign when charging and discharging. It is counted as stored energy here, otherwise gentle discharging would show a negative loss.
