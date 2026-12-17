"""Measure loss of rule decisions when unrelated ready replicas enlarge the inventory."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools

STATES = (
    "healthy",
    "client_only",
    "redis_target_port",
    "redis_down",
    "image",
    "oom",
    "api_host_notready",
    "redis_data_full",
)


def inventory(state, extra):
    cluster = FakeCluster("healthy" if state == "client_only" else state)
    if state == "client_only":
        cluster._clients_lose_redis()
    control = FakeCluster("healthy")
    worker = cluster.deploys["worker"]
    for j in range(extra):
        name = f"worker-7d4b-extra-{j:03}"
        item = copy.deepcopy(control.pods["worker-7d4b-a"])
        item["metadata"]["name"] = name
        cluster.pods[name] = item
        cluster.logs[name] = list(control.logs["worker-7d4b-a"])
    worker["spec"]["replicas"] += extra
    ready = worker["status"]["readyReplicas"] + extra
    worker["status"].update(
        readyReplicas=ready, availableReplicas=ready, updatedReplicas=worker["spec"]["replicas"]
    )
    return cluster


def run(state, extra, limit):
    tools = ReadOnlyTools(FakeRunner(inventory(state, extra).handle), NS, Budget(), max_chars=limit)
    result = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    return result, tools


def decision(result):
    category = result.cause_category if result.status == "root_cause_found" else result.status
    obj = result.object or {}
    return category, (obj.get("kind"), obj.get("name"), obj.get("namespace"))


def report():
    out = {}
    for extra in (0, 16, 30):
        counts = {
            "cases": 0,
            "reference_calls": 0,
            "actual_calls": 0,
            "same_category": 0,
            "same_object_and_category": 0,
            "same_diagnosis": 0,
            "false_clear": 0,
            "service_instead_of_another_object": 0,
            "withheld": 0,
            "min_length": 10**6,
            "max_length": 0,
            "min_returned": 10**6,
            "max_returned": 0,
        }
        for state in STATES:
            reference, full = run(state, extra, 100000)
            bounded, tools = run(state, extra, 6000)
            original = decision(reference)
            current = decision(bounded)
            size = full.trace.events[0]["chars"]
            actual = tools.trace.events[0]["chars"]
            counts["cases"] += 1
            counts["reference_calls"] += full.budget.tool_calls
            counts["actual_calls"] += tools.budget.tool_calls
            counts["same_category"] += original[0] == current[0]
            counts["same_object_and_category"] += original == current
            counts["same_diagnosis"] += reference == bounded
            counts["false_clear"] += (
                bounded.status == "no_fault_found" and reference.status == "root_cause_found"
            )
            counts["service_instead_of_another_object"] += (
                current[1][0] == "Service" and current[1] != original[1]
            )
            counts["withheld"] += bounded.status == "undetermined"
            counts["min_length"] = min(counts["min_length"], size)
            counts["max_length"] = max(counts["max_length"], size)
            counts["min_returned"] = min(counts["min_returned"], actual)
            counts["max_returned"] = max(counts["max_returned"], actual)
        out[str(extra)] = counts
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
