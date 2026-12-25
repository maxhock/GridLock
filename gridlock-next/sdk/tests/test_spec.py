"""Series in a spec: as many rows as the longest look ahead needs, not more."""

import json

import pytest
from gridlock_sdk.spec import read_spec


def write(tmp_path, rows, forecast_steps):
    (tmp_path / "spec").mkdir()
    (tmp_path / "p.csv").write_text("p\n" + "1.0\n" * rows)
    instance = {
        "name": "home",
        "config": {},
        "forecast_steps": forecast_steps,
        "series": {"profile": "p.csv"},
        "inputs": {},
        "outputs": {},
    }
    spec = {
        "process": "home-0",
        "model": "toy:Consumer",
        "clock": {"start": "2023-01-01T00:00:00", "step_s": 900, "steps": 4},
        "max_rounds": 60,
        "peers": [],
        "instances": [instance],
    }
    path = tmp_path / "spec" / "home-0.json"
    path.write_text(json.dumps(spec))
    return path


@pytest.mark.parametrize(("forecast_steps", "rows"), [(0, 4), (1, 4), (3, 6)])
def test_the_last_step_of_the_run_sees_its_whole_forecast(
    tmp_path, forecast_steps, rows
):
    (instance,) = read_spec(write(tmp_path, rows, forecast_steps)).instances
    assert instance.context.series_steps == rows
    assert len(instance.context.series["profile"]["p"]) == rows


def test_a_short_series_is_refused(tmp_path):
    with pytest.raises(ValueError, match="home: series 'profile' needs 6 rows, has"):
        read_spec(write(tmp_path, 5, 3))
