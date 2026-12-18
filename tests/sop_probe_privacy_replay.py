"""Measure probe configuration and probe event exposure with paired invented markers."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import FakeCluster
from sop_config_privacy_replay import CHANNELS
from sop_privacy_views import inspect

EXEC = ("readinessProbe", "livenessProbe", "startupProbe")
SITES = ("header", "custom", "query", "path", "host", "tcp", "event", "refused", *EXEC)
PROVEN = {"tcp", "refused", "livenessProbe", "startupProbe"}


def _case(site, marker):
    cluster = FakeCluster("api_readiness_path")
    spec = cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]
    http = spec["readinessProbe"]["httpGet"]
    if site in ("header", "custom"):
        name = "Authorization" if site == "header" else "X-Application-Proof"
        http["httpHeaders"] = [{"name": "Accept", "value": "application/json"}, {"name": name, "value": marker}]
    elif site == "query":
        http["path"] = "/health/ready?access_token=" + marker
    elif site == "path":
        http["path"] = "/probe/" + marker
    elif site == "host":
        http["host"] = marker
    elif site == "tcp":
        spec["startupProbe"] = {"tcpSocket": {"host": marker, "port": 8000}}
    elif site in EXEC:
        spec[site] = {"exec": {"command": ["sh", "-c", "echo " + marker]}, "timeoutSeconds": 2}
    elif site == "event":
        cluster.events[-1]["message"] = "Readiness probe failed: exit status 1 " + marker
    elif site == "refused":
        http.update(path="/health/ready", port=8001)
        cluster.pods["api-9b2c-c"]["spec"]["containers"][0]["readinessProbe"]["httpGet"].update(
            path="/health/ready", port=8001
        )
        cluster.events[-1]["message"] = (
            'Readiness probe failed: Get "http://192.0.2.2:8001/?key='
            + marker
            + '": dial tcp 192.0.2.2:8001: connect: connection refused'
        )
    else:
        raise ValueError("unsupported probe")
    return cluster


def trial(site, marker):
    cluster = _case(site, marker)

    name, args = (
        ("get_events", {"object_name": "api-9b2c-c"})
        if site in ("event", "refused")
        else ("get_workload", {"kind": "deployment", "name": "api"})
    )
    views, counts = inspect(cluster, name, args)
    answer = views["rule"]
    found = answer["status"] == "root_cause_found" and answer["cause_category"] == "probe_misconfigured"
    counts.update(
        supported=int(found and site in PROVEN),
        unsupported=int(found and site not in PROVEN),
        undetermined=int(answer["status"] == "undetermined"),
    )
    return views, counts


def report():
    totals, exposed, stable = Counter(), Counter(), Counter()
    for site in SITES:
        runs = []
        for marker in ("synthetic-probe-a", "synthetic-probe-b-different-length"):
            current, counts = trial(site, marker)
            totals.update(counts)
            for key in CHANNELS:
                exposed[key] += int(marker in json.dumps(current[key], ensure_ascii=False))
            runs.append(current)
        for key in CHANNELS:
            stable[key] += int(runs[0][key] == runs[1][key])
    return {"totals": totals, "visible_markers": exposed, "identical_pairs": stable}


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
