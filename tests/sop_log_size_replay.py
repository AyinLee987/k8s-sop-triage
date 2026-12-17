"""Measure whether overflow changes a supported decision, using fixed synthetic per-Pod lines."""

from __future__ import annotations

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
    "host",
    "password",
    "redis_cpu",
    "redis_data_full",
    "api_host_notready",
    "api_password_notready",
    "config",
    "command",
)
PADDING = ["normal event " + "x" * 160] * 43


def run(state, mode, limit):
    cluster = FakeCluster(state)
    source = cluster.prev_logs if state in ("config", "command") else cluster.logs
    for pod, lines in list(source.items()):
        if mode == "recent":
            source[pod] = PADDING + lines
        elif mode == "older":
            source[pod] = lines + PADDING
        elif mode == "giant":
            source[pod] = [*lines, "x" * 6200]
        elif mode != "plain":
            raise ValueError("unsupported control")
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget(), max_chars=limit)
    decision = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    return decision, tools


def report():
    out = {}
    for mode in ("plain", "recent", "older", "giant"):
        counts = {
            "cases": 0,
            "reference_found": 0,
            "same_supported": 0,
            "withheld": 0,
            "cleared": 0,
            "calls": 0,
            "reference_calls": 0,
        }
        for state in STATES:
            before, original = run(state, mode, 100000)
            after, bounded = run(state, mode, 6000)
            counts["cases"] += 1
            counts["reference_found"] += before.status == "root_cause_found"
            counts["same_supported"] += (
                before.status == after.status == "root_cause_found"
                and before.object == after.object
                and before.cause_category == after.cause_category
                and before.evidence == after.evidence
            )
            counts["withheld"] += after.status == "undetermined"
            counts["cleared"] += after.status == "no_fault_found"
            counts["calls"] += bounded.budget.tool_calls
            counts["reference_calls"] += original.budget.tool_calls
        out[mode] = counts
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
