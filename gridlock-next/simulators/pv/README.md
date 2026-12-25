# pv

A photovoltaic system that feeds in whatever the weather allows, at unity power factor.
All physics is [pvlib](https://pvlib-python.readthedocs.io)'s PVWatts `ModelChain`:
Erbs splits global irradiance into direct and diffuse, Perez moves it onto the module plane, then come reflection losses, SAPM cell temperature, PVWatts DC power and the PVWatts inverter.

| Key | Default | Meaning |
|---|---|---|
| `peak_power` | required | DC power at standard test conditions |
| `latitude`, `longitude` | required | position, east positive |
| `tilt`, `azimuth` | 30, 180 degree | module orientation, azimuth clockwise from north |
| `losses` | 0.14 | total PVWatts system losses, as a share of DC power |
| `inverter_efficiency` | 0.96 | nominal efficiency |
| `timezone` | `Etc/GMT-1` | time zone of the run's clock |
| `weather` | required | series with `ghi_w_m2` (W/m²), `temp_air_c` (°C), `wind_speed_m_s` (m/s, default 1) |

## Time

The run's clock carries no zone, so `timezone` says what it means.
The default is UTC+1 all year, i.e. German standard time without daylight saving (`Etc` names invert the sign).
A zone with daylight saving is accepted as long as the run does not cross a clock change.
The sun is placed at the middle of each step, matching weather values that are means over the step.

Weather is often hourly and the step shorter. If the irradiance never changes within a clock hour, it is taken for hourly means, and within each hour it follows pvlib's clear sky (Haurwitz) with the hour's mean unchanged. What exceeds the clear sky, such as twilight, stays constant.
Held constant instead, it would put far too much light into the quarter hours of the lowest sun: an east roof at 45 degrees then fed in up to 0.4 W per W peak too much, and 1.2 % more in a year.
With this, 15 min steps stay within 0.015 W per W peak of 1 min steps over the example year.
Weather with any change within an hour is measured finer and used as it is.

## Limits

- Modules are open-rack glass/polymer with -0.35 %/K; the inverter's DC limit equals `peak_power`. Neither is configurable.
- Close-mounted roof modules run hotter and yield a few percent less.
- No shading by neighbours or horizon beyond `losses`, no voltage-dependent or remote curtailment, no reactive power.
- Only hourly weather on the full hours of the run's clock is refined, and only with steps that divide the hour. Half-hourly values, or hourly ones that `align: start` has moved off the full hour, stay constant over their steps, with false peaks at sunrise and sunset.
- Clouds within an hour are not in hourly weather: its power is smoother than the real one.
- Long steps (over an hour) place the sun at a single position and get inaccurate around sunrise and sunset.

The whole run is computed when the simulator starts; systems that differ only in `peak_power` share the result.
