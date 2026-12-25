# load

An electrical load whose power is known in advance: it does not react to voltage or set points.
It may have children (`pv`, `battery`, `hems`), which makes it a home without a thermal model.

- `profile` replays a series of active and, optionally, reactive power.
- `standard_profile` follows a BDEW standard load profile from
  [demandlib](https://github.com/oemof/demandlib), scaled to `annual_energy`.
  German public holidays come from the [holidays](https://github.com/vacanza/holidays) package.

| Key | Meaning |
|---|---|
| `profile` | series with `power_w` (W) and `reactive_power_var` (var, default 0) |
| `standard_profile` | `h0`, `h0_dyn`, `h25`, `p25`, `s25`, `g0`-`g6`, `g25`, `l0`-`l2`, `l25` |
| `annual_energy` | energy per calendar year; required with a standard profile, may be `infdb` |
| `power_factor` | inductive power factor of a standard profile; 1 if not set |
| `scale` | factor on active and reactive power, default 1 |

Exactly one of `profile` and `standard_profile` must be set.
For households prefer `h25`, or `h0_dyn` for the 1999 profile; plain `h0` lacks the seasonal factor BDEW prescribes.
`p25` and `s25` are the grid draw of homes that already have PV, or PV and a battery: do not add those as children.

Each calendar year is normalised to `annual_energy`, because the published profiles miss it by up to a percent depending on the weekdays.
They are defined in legal time, while the run's clock is UTC+1 all year. During daylight saving a profile is therefore looked up an hour ahead: what is due at 19:00 legal time happens at 18:00 on the clock. A year on the clock still uses exactly `annual_energy`.
The profiles have 15-minute values; longer steps take the mean, shorter ones repeat it.

## Limits

- Standard profiles describe the mean of many customers. A single home on one is far too smooth; use `profile` for peaks.
- Only nationwide holidays count, not those of single federal states.
- A `profile` series is replayed on the run's clock as it is. Shift one that was recorded in legal time before.
