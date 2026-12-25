"""Toy nets are JSON files: {"slacks_kv": [...], "loads": {index: vn_kv}}."""

import json
import sys
from pathlib import Path

BUILT_IN = {"pair": {"slacks_kv": [0.4], "loads": {"0": 0.4, "1": 0.4}}}

request, response = map(Path, sys.argv[1:])
nets = {}
for name, wanted in json.loads(request.read_text())["nets"].items():
    source = wanted["source"]
    print("INFO preparing", name)
    if "network" in source:
        if source["network"] not in BUILT_IN:
            sys.exit(f"no network called {source['network']}")
        net = BUILT_IN[source["network"]]
    else:
        net = json.loads(Path(source["file"]).read_text())
    if net.get("own_power"):
        print("WARNING own power removed")
    Path(wanted["output"]).write_text(json.dumps(net))
    nets[name] = {
        "buses": len(net["loads"]) + 1,
        "slacks": [{"bus": 0, "vn_kv": kv} for kv in net["slacks_kv"]],
        "loads": {
            i: {
                "bus": int(i),
                "vn_kv": kv,
                "name": f"L{i}",
                "attributes": {"vertex": i},
            }
            for i, kv in net["loads"].items()
        },
    }
response.write_text(json.dumps({"nets": nets}))
