"""The one exception the client raises for anything wrong with InfDB or its data."""


class InfdbError(Exception):
    """InfDB cannot be reached or does not hold what was asked for."""
