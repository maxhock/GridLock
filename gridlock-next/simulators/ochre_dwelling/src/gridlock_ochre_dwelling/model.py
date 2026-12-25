"""A residential building simulated by OCHRE, one OCHRE update per step."""

import calendar
import contextlib
import io
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import ochre
from gridlock_sdk import Clock, Context, Model, Value
from ochre.utils import convert, default_input_path

W_PER_KW = 1000.0

_SHIPPED = Path(default_input_path)
DEFAULT_HPXML = _SHIPPED / "Input Files" / "bldg0112631-up11.xml"
DEFAULT_SCHEDULE = _SHIPPED / "Input Files" / "bldg0112631_schedule.csv"
DEFAULT_WEATHER = _SHIPPED / "Weather" / "USA_CO_Denver.Intl.AP.725650_TMY3.epw"

# The lowest OCHRE verbosity whose results include the indoor temperature.
_VERBOSITY = 3


@dataclass(frozen=True)
class _Step:
    """What OCHRE simulated for one step."""

    p_w: float
    q_var: float
    details: Mapping[str, float]


class Dwelling(Model):
    """A whole home whose demand depends on nothing but its own inputs.

    Neither the grid nor a controller can influence it, so OCHRE may run ahead of
    the co-simulation: the first entry of `_ahead` is the current step, the others
    are the steps a controller wants to foresee.
    """

    def __init__(self, context: Context) -> None:
        """Build the home and simulate its warm-up."""
        super().__init__(context)
        config, clock = context.config, context.clock
        self._window = max(context.forecast_steps, 1)
        duration = timedelta(seconds=(clock.steps + self._window - 1) * clock.step_s)
        warm_up = timedelta(seconds=config["initialization"])
        _check_times(context.name, clock, max(duration, warm_up))
        weather = Path(config["weather"] or DEFAULT_WEATHER)
        if weather.suffix.lower() != ".epw":
            raise ValueError(f"{context.name}: weather {weather} is not an EPW file")
        seed = config["seed"]
        with self._ochre_output_logged():
            self._home = ochre.Dwelling(
                name=context.name,
                start_time=clock.start,
                time_res=timedelta(seconds=clock.step_s),
                duration=duration,
                initialization_time=warm_up,
                hpxml_file=str(config["hpxml"] or DEFAULT_HPXML),
                hpxml_schedule_file=str(config["schedule"] or DEFAULT_SCHEDULE),
                weather_file=str(weather),
                # OCHRE hashes a string itself: homes differ, runs repeat.
                seed=context.name if seed is None else seed,
                verbosity=_VERBOSITY,
                save_results=False,
            )
        self._ahead: deque[_Step] = deque(maxlen=self._window)

    def begin_step(self, step: int, time: datetime) -> Mapping[str, Value]:
        """Advance OCHRE by one step; announce the demand if a controller listens."""
        with self._ochre_output_logged():
            for _ in range(self._window if step == 0 else 1):
                self._ahead.append(self._advance())
        if "state" not in self.context.outputs:
            return {}
        return {
            "state": {"kind": "forecast", "forecast_w": [s.p_w for s in self._ahead]}
        }

    def solve(self, inputs: Mapping[str, Value]) -> Mapping[str, Value]:
        """Return the demand of the current step."""
        return {"p_w": self._ahead[0].p_w, "q_var": self._ahead[0].q_var}

    def end_step(self) -> Mapping[str, float]:
        """Report temperatures, thermal equipment and gas use."""
        return self._ahead[0].details

    def _advance(self) -> "_Step":
        """Simulate the next step."""
        result = self._home.update()
        # OCHRE also keeps every step for a report that nobody asks for.
        self._home.results.clear()
        outdoor = self._home.envelope.current_schedule["Ambient Dry Bulb (C)"]
        gas = result["Total Gas Power (therms/hour)"]
        return _Step(
            p_w=result["Total Electric Power (kW)"] * W_PER_KW,
            q_var=result["Total Reactive Power (kVAR)"] * W_PER_KW,
            details={
                "indoor_temperature_c": result["Temperature - Indoor (C)"],
                "outdoor_temperature_c": outdoor,
                "hvac_heating_w": _end_use_w(result, "HVAC Heating"),
                "hvac_cooling_w": _end_use_w(result, "HVAC Cooling"),
                "water_heating_w": _end_use_w(result, "Water Heating"),
                "gas_w": convert(gas, "therms/hour", "W"),
            },
        )

    @contextlib.contextmanager
    def _ochre_output_logged(self) -> Iterator[None]:
        """Turn OCHRE's prints, its only way to warn, into log messages."""
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                yield
        finally:
            for line in output.getvalue().splitlines():
                self.context.log.info("OCHRE: %s", line)


def _end_use_w(result: Mapping[str, float], end_use: str) -> float:
    """Return an end use's electric power; OCHRE omits those without a device."""
    return result.get(f"{end_use} Electric Power (kW)", 0.0) * W_PER_KW


def _check_times(name: str, clock: Clock, duration: timedelta) -> None:
    """Refuse time axes OCHRE cannot match to its annual input files."""
    if clock.step_s % 60 or 3600 % clock.step_s:
        raise ValueError(
            f"{name}: OCHRE needs a step of whole minutes that divides one hour, "
            f"not {clock.step_s:g} s"
        )
    midnight = clock.start.replace(hour=0, minute=0, second=0, microsecond=0)
    if (clock.start - midnight) % timedelta(seconds=clock.step_s):
        raise ValueError(
            f"{name}: OCHRE needs a start on a multiple of the {clock.step_s:g} s "
            f"step after midnight, not {clock.start.isoformat()}"
        )
    end = clock.start + duration
    year = clock.start.year
    if calendar.isleap(year) or end > datetime(year + 1, 1, 1):
        raise ValueError(
            f"{name}: OCHRE simulates only within one year of 365 days, not "
            f"{clock.start.isoformat()} to {end.isoformat()} (including warm-up "
            "and forecast)"
        )
