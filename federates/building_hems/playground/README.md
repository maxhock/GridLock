# HEMS playground

The `building_hems` federate without HELICS: the real `Hems`, `BandStrategy`, `Battery` and contract, wired together in one Python process, with a made-up house. It is not part of the image.

## Why

Whether the HEMS and its devices settle in one step or run one step behind (D45, issue #73) is a question of order and timing. In the stack that is spread over three containers and a broker, and a run takes minutes. Here one command prints the same exchange as one trace, so you can:

- read who read what, and how old it was, before trusting a timing change;
- compare `iterate` and `lag` on the same day, where the only difference is the lag;
- try a new strategy (`strategy.py`) on a day of made-up load before it goes into a federate.

It uses the federate's own `hems.py`, `strategy.py`, `contract.py` and `devices.py`, so what it shows is what the federate does. Only the transport differs: a `Link` here, HELICS in `adapters.py`.

## How

```
cd federates/building_hems/playground
python play.py                       # settle inside each step (iterate)
python play.py --mode lag            # one round per step, every link one step behind
python play.py --target 500 --quiet  # summary table only
pytest -q                            # also run in the image's test stage
```

Read the trace top to bottom: `t=` is the simulation time and `it=` the round within the step. `lag=3600s STALE` marks data that is one step old. `settle` says whether the HEMS got an answer to its current request, and `report` is what the grid gets (house plus battery).

## Files

| File | What it holds |
|---|---|
| `play.py` | the run: `run(strategy, mode, steps)`, a made-up 24 h day, the command line |
| `link.py` | `Link(delay)`: a value from one role to another like a HELICS publication. `delay=1` is the one-step-behind case |
| `envelope.py` | `Envelope`: replays a list of house loads in place of the OCHRE house |
| `conftest.py` | puts the HEMS directory on the path for pytest |
| `test_*.py` | the whole case in both modes, `Link`, `Envelope` |

## Limits

- The house is a replayed load list, not OCHRE, and nothing reacts to the battery. It shows the HEMS and battery timing, not the thermal behaviour.
- For the real federates use `config/experiment-ochre-hems.yml` and `...-hems-lag.yml`. The Grafana dashboard "HEMS: lag vs settled" plots both runs.
- The playground has no plots. The dashboard covers them.
