"""Vary only the actual launch configuration while the Deployment and event remain fixed."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from sop_probe_binding_replay import make, pair
from sop_probe_judge_replay import proposal
from sop_probe_replay import GROUPS

MARKER = "synthetic-private-parameter"
CHANGES = (
    "right_path",
    "other_path",
    "private_path",
    "host",
    "headers",
    "https",
    "port",
    "listener",
    "duplicate_port",
    "udp",
    "exec",
    "missing",
    "other_name",
    "extra_container",
)
VALID = ("untouched", "default_http", "cadence")


def launch(case, change):
    cluster = make(case, "bound")
    pod_name = proposal(case)["evidence"][0].split(" ", 1)[0].split("/")[1]
    pod = cluster.pods[pod_name]
    containers = pod["spec"]["containers"]
    container = containers[0]
    ready = case == "api_readiness_path"
    key = "readinessProbe" if ready else "livenessProbe"
    probe = container[key]
    http = probe["httpGet"]
    if change == "right_path":
        http["path"] = "/health/ready" if ready else "/health/live"
    elif change == "other_path":
        http["path"] = "/live"
    elif change == "private_path":
        http["path"] = "/internal/" + MARKER
    elif change == "host":
        http["host"] = MARKER
    elif change == "headers":
        http["httpHeaders"] = [{"name": "X-Test", "value": MARKER}]
    elif change == "https":
        http["scheme"] = "HTTPS"
    elif change == "port":
        http["port"] = 8001
    elif change == "listener":
        container["ports"][0]["containerPort"] = 9000
    elif change == "duplicate_port":
        container["ports"].append(deepcopy(container["ports"][0]))
    elif change == "udp":
        container["ports"][0]["protocol"] = "UDP"
    elif change == "exec":
        probe["exec"] = {"command": [MARKER]}
    elif change == "missing":
        del container[key]
    elif change == "other_name":
        container["name"] = "another"
    elif change == "extra_container":
        containers.append({"name": "sidecar"})
    elif change == "default_http":
        http["scheme"] = "HTTP"
    elif change == "cadence":
        probe["periodSeconds"] = 11
    elif change != "untouched":
        raise ValueError(change)
    return cluster


def report():
    rows = {}
    for case in GROUPS["probes"]:
        for change in VALID + CHANGES:
            code, rule, text, tools, checks = pair(case, launch(case, change))
            row = rows.setdefault("valid" if change in VALID else case, Counter())
            row.update(
                cases=1,
                code=int(code.cause_category == "probe_misconfigured"),
                rule=int(rule.cause_category == "probe_misconfigured"),
                pending=int(code.status == rule.status == "undetermined"),
                proof=int("探针核对" in text),
                leaked=int(MARKER in repr((text, code, rule, tools._cache, checks._cache))),
                code_reads=len(tools.runner.calls),
                rule_reads=len(checks.runner.calls),
                scripted=tools.budget.model_calls,
            )
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
