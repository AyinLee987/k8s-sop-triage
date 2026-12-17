"""Compare the influence of invented startup arguments on five observable views."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests"), str(Path(__file__).resolve().parent)]

from fake_cluster import FakeCluster
from sop_config_privacy_replay import CHANNELS
from sop_privacy_views import inspect

POD = "worker-7d4b-a"
SITES = (
    "shell",
    "exe",
    "module",
    "tail",
    "args",
    "split",
    "sidecar",
    "api",
    "redis",
    "slow",
    "waiting",
    "overview",
    "crash",
)
EXPECTED = {"api": "probe_misconfigured", "redis": "dependency_config_error"}


def setup(site, marker):
    state = {
        "api": "api_readiness_path",
        "redis": "redis_secret_key",
        "slow": "worker_slow",
        "waiting": "start_error",
        "overview": "start_error",
    }.get(site, "command")
    cluster = FakeCluster(state)
    name = site if site in ("api", "redis") else "worker"
    spec = cluster.sts if name == "redis" else cluster.deploys[name]
    containers = spec["spec"]["template"]["spec"]["containers"]
    container = containers[0]
    if site in ("waiting", "overview", "crash"):
        waiting = cluster.pods[POD]["status"]["containerStatuses"][0]["state"]["waiting"]
        waiting["message"] += " --extra=" + marker
        if site == "overview":
            return cluster, "overview", {}
        return cluster, "get_pod", {"name": POD}
    if site == "shell":
        container["command"] = ["sh", "-c", "exec run --token=" + marker]
    elif site == "exe":
        container["command"][0] = marker
    elif site == "module":
        container["command"][2] = "app." + marker
    elif site == "tail":
        container["command"].append(marker)
    elif site == "split":
        container.update(command=["worker", "--key"], args=[marker])
    elif site == "sidecar":
        containers.append({"name": "collector", "args": ["--private", marker]})
    elif site == "redis":
        container["args"].extend(["--requirepass", marker])
    elif site in ("args", "api", "slow"):
        container["args"] = ["--token=" + marker]
    else:
        raise ValueError("unknown entrypoint control")
    return cluster, "get_workload", {"name": name, "kind": spec["kind"].lower()}


def trial(site, marker):
    views, counts = inspect(*setup(site, marker))
    rule = views["rule"]
    counts.update(
        unaffected=int(site in EXPECTED and rule["cause_category"] == EXPECTED[site]),
        slow=int(rule["cause_category"] == "processing_too_slow"),
        startup=int(rule["cause_category"] == "wrong_command"),
        held=int(rule["status"] == "undetermined"),
    )
    return views, counts


def report():
    totals, visible, stable = Counter(), Counter(), Counter()
    for site in SITES:
        runs = []
        for marker in ("invented_a", "invented_longer_b"):
            views, counts = trial(site, marker)
            totals.update(counts)
            for key in CHANNELS:
                visible[key] += int(marker in json.dumps(views[key], ensure_ascii=False))
            runs.append(views)
        for key in CHANNELS:
            stable[key] += int(runs[0][key] == runs[1][key])
    return {"totals": totals, "visible_markers": visible, "identical_pairs": stable}


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
