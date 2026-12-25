"""Experiments with toy simulators, written and taken through the core's stages."""

import json
from pathlib import Path

import pytest
import yaml

from gridlock.errors import ExperimentError
from gridlock.experiment import load_experiment
from gridlock.manifests import load_manifests
from gridlock.prepare import prepare_run

SIMULATORS = Path(__file__).parent / "fixtures" / "simulators"


def net(loads, slacks=(0.4,)):
    """Return a toy net from {index: vn_kv} or a list of 0.4 kV loads."""
    if not isinstance(loads, dict):
        loads = dict.fromkeys(loads, 0.4)
    return {"slacks_kv": list(slacks), "loads": {str(i): v for i, v in loads.items()}}


class Workshop:
    """Writes experiments and takes them through the stages of the core."""

    def __init__(self, folder, python):
        self.folder = folder
        self.data = folder / "data"
        self.data.mkdir()
        self.python_for = lambda manifest: python
        self.file("lv.json", net([1, 2, 3]))

    def file(self, name, content):
        path = self.data / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content)
        path.write_text(text)
        return path

    def write(self, federation, **top):
        raw = {
            "name": "toy",
            "duration": "4h",
            "step": "1h",
            "data": "data",
            "federation": federation,
        } | top
        raw = {key: value for key, value in raw.items() if value is not None}
        path = self.folder / "experiment.yaml"
        path.write_text(yaml.safe_dump(raw, sort_keys=False))
        return path

    def load(self, federation, **top):
        path = self.write(federation, **top)
        return load_experiment(path, load_manifests(SIMULATORS), self.data)

    def plan(self, federation, **top):
        run_dir = self.folder / "run"
        experiment = self.load(federation, **top)
        return prepare_run(experiment, self.python_for, run_dir, self.folder / "cache")

    def problems(self, federation, stage="load", **top):
        with pytest.raises(ExperimentError) as caught:
            getattr(self, stage)(federation, **top)
        return caught.value.problems


def grid(*children, id="lv", file="lv.json", **more):
    config = {"file": file} if file else {}
    config |= more.pop("config", {})
    return {
        "id": id,
        "type": "toy-grid",
        "config": config,
        "children": list(children),
    } | more


def home(*children, id="home", power="1 kW", **more):
    config = {"power": power} if power else {}
    config |= more.pop("config", {})
    return {
        "id": id,
        "type": "toy-home",
        "config": config,
        "children": list(children),
    } | more


def battery(id="battery", **more):
    config = {"capacity": "4 kWh"}
    return {"id": id, "type": "toy-battery", "config": config} | more


def ems(*controls, id="ems", **config):
    return {
        "id": id,
        "type": "toy-ems",
        "config": {"controls": list(controls)} | config,
    }
