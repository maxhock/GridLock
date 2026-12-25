"""An experiment workshop and a Python for its toy simulators."""

from pathlib import Path

import pytest
from toys import Workshop

from gridlock.environments import sync

ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="session")
def sdk_python():
    """The toys need nothing but the SDK, so its environment runs them all."""
    return sync(ROOT / "sdk")


@pytest.fixture
def workshop(tmp_path, sdk_python):
    return Workshop(tmp_path, sdk_python)
