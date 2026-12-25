# tools

`make_example_data.py` writes everything in `../data`:

| File | Content |
|---|---|
| `grids/hv_110kv.json` | 110 kV mesh behind two 380/110 kV transformers; 4 loads, each a place for an MV grid |
| `grids/mv_20kv.json` | 110/20 kV transformer, open cable ring (loads 0-5) and overhead branch (loads 6-7) |
| `grids/lv_rural_20kv.json` | 20/0.4 kV, 250 kVA, 12 homes on two overhead feeders |
| `grids/lv_suburban_20kv.json` | 20/0.4 kV, 400 kVA, 15 homes on three cable feeders |
| `grids/district_20kv.json`, `grids/district_20kv/load_<i>.json` | 20 kV feeder with 4 loads, and an LV grid each for loads 0-2 (`placement: files`) |
| `weather/munich_synthetic_2023.csv` | hourly means: `temp_air_c`, `ghi_w_m2`, `wind_speed_m_s` |
| `prices/synthetic_dynamic_2023.csv` | hourly `import_price` in EUR/kWh |
| `households/family_2023.csv` | 15 min means: `power_w` without heating, `internal_gains_w` of the people only |

Everything is synthetic; nothing describes a real grid, place or person.

- **Grids** use pandapower's standard types. Each is refused unless its voltages stay within 0.95-1.05 pu and its loadings below 100 % at nominal load, 5 kW per home.
- **Weather** is pvlib's clear sky over Munich, reduced by a random cloud cover (Kasten and Czeplak), and a temperature with seasons, daily cycle and fronts. It is not a measured or typical year.
- **Prices** follow demand, the sun and the wind of that weather, plus fees and VAT. They are not market data.
- **Household** switches appliances at random, most often when demandlib's BDEW profile H25 is high.

All times are UTC+1 without daylight saving. A value holds from its time to the next.
The tables cover 2023 exactly, so a run with a 24 h forecast must end by December 31, 00:00, plus one step.

```bash
uv run python make_example_data.py   # rewrite ../data
uv run pytest                        # the committed files are exactly what the script writes
```

The seed is fixed. A new version of a pinned library may still change the last digits; commit the new files with it.
