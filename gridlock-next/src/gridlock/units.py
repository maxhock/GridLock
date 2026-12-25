"""Quantities with units, as written in experiments and manifests."""

import re

import pint

units: pint.UnitRegistry = pint.UnitRegistry()
units.define("volt_ampere_reactive = volt * ampere = var")
units.define("euro = [currency] = EUR")

_QUANTITY = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(\S.*?)\s*")
_CALENDAR_UNITS = ("month", "year", "century", "millennium", "eon")


def is_number(value: object) -> bool:
    """Return whether a YAML value is a number; YAML's true and false are not."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def parse_quantity(value: object, unit: str) -> float:
    """Return the magnitude of `"5 kWh"` in `unit`.

    A bare number is accepted only for a dimensionless unit: anywhere else it leaves
    open whether 5 means W or kW.
    """
    if is_number(value):
        if not units.Quantity(1, unit).dimensionless:
            raise ValueError(f"'{value}' needs a unit, for example '{value} {unit}'")
        return float(value)  # type: ignore[arg-type]
    match = _QUANTITY.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"'{value}' is not a quantity such as '5 {unit}'")
    try:
        quantity = units.Quantity(float(match[1]), match[2])
        return float(quantity.to(unit).magnitude)
    except pint.DimensionalityError as error:
        raise ValueError(f"'{value}' cannot be converted to {unit}") from error
    except Exception as error:
        # pint evaluates the text: '(net' or 'W/0' raise what Python makes of them.
        raise ValueError(f"'{value}' has an unknown unit '{match[2]}'") from error


def parse_duration(value: object) -> float:
    """Return a duration in seconds; a bare number is seconds."""
    seconds = float(value) if is_number(value) else parse_quantity(value, "s")  # type: ignore[arg-type]
    if isinstance(value, str) and _has_calendar_unit(value):
        raise ValueError(
            f"'{value}' has no fixed length; give days, or for a run its 'end'"
        )
    if seconds <= 0:
        raise ValueError(f"'{value}' is not a positive duration")
    return seconds


def _has_calendar_unit(duration: str) -> bool:
    """Tell whether a valid duration is in months or years, which pint averages."""
    match = _QUANTITY.fullmatch(duration)
    assert match
    return str(units.Unit(match[2])).endswith(_CALENDAR_UNITS)


def conversion_factor(source: str, target: str) -> float:
    """Return the factor that turns values in one unit into another."""
    try:
        return float(units.Quantity(1.0, source).to(target).magnitude)
    except pint.PintError as error:
        raise ValueError(f"cannot convert {source} to {target}") from error
