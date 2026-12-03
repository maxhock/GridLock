# battery

A battery as a device: a power request goes in, what really flowed comes out.
The model is the plain `Battery` of `federates/building_hems/devices.py`, the one the HEMS playground uses, so a run in the stack can be compared with `playground/play.py`.

It makes no decisions.
The HEMS decides what to ask for.
That keeps the interface the one a container for real hardware has, so the two can swap with nothing else changing.

## Interface

HELICS keys are discovered from the federation config by suffix, never built from names.
composegen wires them under a `building-hems`:

| Direction | Key suffix | Type | Meaning |
|---|---|---|---|
| in | `request` | double, W | Power wanted. Positive charges, negative discharges. |
| out | `state` | string, JSON | A `BatteryState` (`federates/building_hems/contract.py`): the step it answers, the request it answers, the power that really flowed, state of charge, and what it could do next. |

Settings come from the metadata store: `capacity_kwh` and `max_power_kw`, from the `capacity` and `power` of the `battery` node.

The battery answers each distinct request once per step, so a HEMS can change its mind and be answered again.
The answer becomes real when the next step begins.

## Build

The contract, the battery model and `iterating.py` come from `federates/building_hems` through a build context:

```bash
docker build --build-context hems=../building_hems --target test -t battery-test .
```

The generated compose file passes the same context.
