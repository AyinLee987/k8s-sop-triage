"""Synthetic event attribution controls for the rule diagnostic, with no live reads."""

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

GROUPS = {
    "probes": ("api_readiness_path", "probe", "liveness_storm"),
    "wrong_event": ("sibling", "suffix", "kind", "reason", "type", "wrong_probe"),
    "unresolved": ("missing", "clipped", "clean", "empty", "no_readiness_logs", "right_path"),
    "config": ("peer_noise", "local_noise"),
    "dependencies": ("api_host_notready", "api_password_notready"),
}


def fixture(case):
    if case in GROUPS["config"]:
        cluster = FakeCluster("config")
        pod = "worker-7d4b-a" if case == "local_noise" else "worker-unrelated"
        cluster._ev(pod, "Unhealthy", "Readiness probe failed: HTTP probe failed with statuscode: 503")
    elif case in GROUPS["wrong_event"] or case in ("right_path", "no_readiness_logs"):
        cluster = FakeCluster("api_readiness_path")
        event = cluster.events[-1]
        obj = event["involvedObject"]
        if case == "sibling":
            obj["name"] = "api-6c9f-b"
        if case == "suffix":
            obj["name"] += "-more"
        if case == "kind":
            obj["kind"] = "Deployment"
        if case == "reason":
            event["reason"] = "Other"
        if case == "type":
            event["type"] = "Normal"
        if case == "wrong_probe":
            event["message"] = event["message"].replace("Readiness", "Liveness")
        if case == "right_path":
            cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"][
                "path"
            ] = "/health/ready"
        if case == "no_readiness_logs":
            del cluster.logs[obj["name"]]
    elif case in GROUPS["unresolved"]:
        cluster = FakeCluster("api_host_notready")
        pod = "api-9b2c-c"
        if case == "missing":
            del cluster.logs[pod]
        if case == "clipped":
            cluster.logs[pod].append("x" * 6200)
        if case == "clean":
            cluster.logs[pod] = ["Application startup complete"]
        if case == "empty":
            cluster.logs[pod] = []
    else:
        if case not in GROUPS["probes"] + GROUPS["dependencies"]:
            raise ValueError("unsupported fixture")
        cluster = FakeCluster(case)
    return cluster


def run(case):
    tools = ReadOnlyTools(FakeRunner(fixture(case).handle), NS, Budget())
    decision = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    return decision, tools


def report():
    out = {}
    for group, cases in GROUPS.items():
        counters = {
            "cases": len(cases),
            "calls": 0,
            "probe": 0,
            "unresolved": 0,
            "value_error": 0,
            "dependency": 0,
        }
        for case in cases:
            decision, tools = run(case)
            counters["calls"] += tools.budget.tool_calls
            counters["probe"] += decision.cause_category == "probe_misconfigured"
            counters["unresolved"] += decision.status == "undetermined"
            counters["value_error"] += (
                decision.cause_category == "invalid_config_value" and "ValueError" in repr(decision.evidence)
            )
            counters["dependency"] += decision.cause_category in (
                "dependency_unreachable",
                "dependency_auth_failed",
            )
        out[group] = counters
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
