"""The two ways a command can fail for a reason the user should read."""

from collections.abc import Iterable


class ExperimentError(Exception):
    """An experiment, a manifest or its data is wrong; carries every problem found."""

    def __init__(self, problems: Iterable[str]) -> None:
        """Keep each distinct problem once, in the order found."""
        self.problems = list(dict.fromkeys(problems))
        super().__init__("\n".join(self.problems))


class RunError(Exception):
    """A run that was started did not finish."""


class Problems:
    """Collects problems so that all of them are reported at once."""

    def __init__(self) -> None:
        """Start without problems."""
        self._found: list[str] = []

    def add(self, where: str, message: object) -> None:
        """Note a problem at a node path or file."""
        self._found.append(f"{where}: {message}")

    def include(self, error: ExperimentError) -> None:
        """Take over the problems of a part that was checked on its own."""
        self._found.extend(error.problems)

    def raise_if_any(self) -> None:
        """Raise one error naming everything collected so far."""
        if self._found:
            raise ExperimentError(self._found)
