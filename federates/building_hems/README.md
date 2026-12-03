# building_hems: the HEMS of one building

A HEMS sits on the grid side of a building. It talks to the building's devices, settles final values with them, and tells the grid one number: the sum.

```
ochre-house ──envelope_state──► HEMS ──request──► battery
 (envelope)                      ▲  ▲                │
                                 │  └─────state──────┘      HEMS ──active/reactive power──► grid
                                 └ strategy (band rule)
```

- **The HEMS is the only federate of the building that talks to the grid.** Neither the HEMS nor its devices read anything from the grid: the root grid waits for the other federates, so an iterating federate that also depended on it would deadlock (D45).
- **A strategy is the part you swap.** `strategy.py` has `BandStrategy`, the rule of OCHRE's aggregator: keep the meter inside a band. `min_w = max_w` is a single target. New strategies go into `STRATEGIES`; composegen knows the names in `HEMS_STRATEGY_FIELDS` (`composegen/transform.py`).
- **A device is anything that speaks the contract** (`contract.py`). The battery is `federates/battery`; a real lab battery would be another container with the same `request` in and `state` out. The house is `federates/ochre_house`.

This directory holds the HEMS federate (`main.py`) and, in `playground/`, a plain-Python playground (`play.py`, no HELICS). They share `hems.py`, `strategy.py` and `contract.py`, so what the playground shows is what the federate does. The playground is not part of the image.

## The contract

Every record carries `time`, the simulation time it was made for. A reader that sees `time < now` is working with old data; the HEMS trace says so (`lag=3600s STALE`). Power is in W; **positive = consumption**, so a charging battery is positive.

| Record | From → to | Key suffix | Fields |
|---|---|---|---|
| `EnvelopeState` | ochre-house → HEMS | `envelope_state` | `time`, `house_load_w` (the house's own power), `indoor_c`, `reactive_var` |
| request | HEMS → battery | `request` | one double, W; positive charges. Sent once per change. |
| `BatteryState` | battery → HEMS | `state` | `time`, `requested_w` (the request it answers), `power_w` (what flowed, cut to the limits), `soc` (0 to 1, after the step), `max_charge_w`, `max_discharge_w` |
| grid power | HEMS → grid | `load_<idx>/active_power`, `load_<idx>/reactive_power` | double, W and VAr: house plus battery |
| HEMS `state` | HEMS → results DB | `state` | `grid_exchange`, `loads_w` (`house`, `battery`, `grid_total`), `battery` (`power_w`, `soc`, `requested_w`), `hems` (`settled`, `rounds`, `mode`) |

HELICS keys are discovered by suffix from the federation config (`find_key` in `iterating.py`), never built from names. An input nobody has published to yet reads as a bare number; the HEMS treats that as "nothing yet".

The settings come through the metadata store: the HEMS gets `strategy` and `iterate`, the battery `capacity_kwh`, `max_power_kw` and `iterate`, the house its OCHRE inputs and `iterate`.

### To put a real device in place of a simulated one

Make a container that reads `request`, drives the device, and publishes a `BatteryState` as JSON on `state`, with the `requested_w` it was asked for echoed back. composegen wires it by class, so give it its own class and image in `map_params_to_class`; the HEMS needs no change.

## Timing: settled or one step behind

`iterate: true` on the `building-hems` node: HEMS and devices iterate within a step (HELICS `request_time_iterative`). The HEMS reads, decides, sends the request if it changed, reads the answer, and is done when the battery has answered this step to this very request (`settle ... ack=OK`). Needs 3 to 4 rounds on the stack, 2 in the playground.

`iterate: false`: plain time steps, one round, every link one step behind. Same code, so the difference in the results is the lag alone. On the minimal cube (`config/experiment-ochre-hems.yml` and `...-hems-lag.yml`) the meter is 15 W off a 350 W target on average when settled and about 90 W off with the lag. The Grafana dashboard "HEMS: lag vs settled" plots both runs.

## Playground

`playground/` runs the same HEMS without HELICS, to read the timing step by step. See [playground/README.md](playground/README.md).

| File | What it holds |
|---|---|
| `contract.py` | the records (`EnvelopeState`, `BatteryState`, `Commands`), `to_json` / `from_json` |
| `strategy.py` | `Strategy`, `BandStrategy`, `make_strategy` |
| `hems.py` | `Hems.turn` (one round), `Hems.report`, and the `Source` / `Sink` the HEMS reads and writes through |
| `adapters.py` | `HelicsIn` / `HelicsOut`: the same `read` / `send` as the playground's `Link`, backed by HELICS |
| `main.py`, `iterating.py` | the federate; `iterating.py` is shared with the other images |
| `devices.py` | the simulated `Battery`; the battery image uses it |
| `steplog.py` | the one trace line format |
| `playground/` | the plain-Python run of the same HEMS: `play.py`, `link.py`, `envelope.py` (see its README) |

## Build

The image takes everything it needs from this directory. The `ochre_house` and `battery` images take `contract.py`, `iterating.py` and (battery) `devices.py` from here through the `hems` build context; the generated compose file passes it, and by hand it is `--build-context hems=../building_hems`.
