"""Audit Redis event attribution with simulated tools and a fixed, non-adaptive reply."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

NOISE = (
    "prefix",
    "suffix",
    "service",
    "reason",
    "normal",
    "liveness",
    "startup",
    "old",
    "missing_time",
    "bad_time",
    "namespace",
    "metadata_namespace",
    "uid",
    "no_uid",
    "field",
)
VALID = ("plain", "uid_match", "event_time", "offset")
STATES = ("secret_rotated", "redis_runtime_auth", "password")
AUTH = "Readiness probe failed: AUTH failed: WRONGPASS private-extra"
EXPECTED = {
    "secret_rotated": ("dependency_auth_failed", "Secret", "redis-auth"),
    "redis_runtime_auth": ("dependency_config_error", "StatefulSet", "redis"),
    "password": ("dependency_auth_failed", "Deployment", "worker"),
}


def build(state, mode):
    cluster = FakeCluster(state)
    if state == "redis_runtime_auth":
        cluster.events.pop()
    cluster._ev("redis-0", "Unhealthy", AUTH)
    event = cluster.events[-1]
    target = event["involvedObject"]
    if mode in ("prefix", "suffix"):
        target["name"] = "redis-backup-0" if mode == "prefix" else "redis-0-old"
    elif mode == "service":
        target["kind"] = "Service"
    elif mode == "reason":
        event["reason"] = "Failed"
    elif mode == "normal":
        event["type"] = "Normal"
    elif mode in ("liveness", "startup"):
        event["message"] = AUTH.replace("Readiness", mode.title())
    elif mode == "old":
        cluster.pods["redis-0"]["metadata"]["creationTimestamp"] = "2026-11-20T10:04:00Z"
        event["lastTimestamp"] = "2026-11-20T10:03:00Z"
    elif mode == "missing_time":
        del event["lastTimestamp"]
    elif mode == "bad_time":
        event["lastTimestamp"] = "unusable"
    elif mode == "namespace":
        target["namespace"] = "other"
    elif mode == "metadata_namespace":
        event["metadata"] = {"namespace": "other"}
    elif mode in ("uid", "no_uid", "uid_match"):
        cluster.pods["redis-0"]["metadata"]["uid"] = "pod-current"
        if mode != "no_uid":
            target["uid"] = "pod-current" if mode == "uid_match" else "pod-earlier"
    elif mode == "field":
        target["fieldPath"] = "spec.containers{sidecar}"
    elif mode == "event_time":
        event["eventTime"] = event.pop("lastTimestamp")
    elif mode == "offset":
        event["lastTimestamp"] = "2026-11-20T02:05:00-08:00"
    elif mode != "plain":
        raise ValueError("unexpected control")
    return cluster


def tools_for(cluster):
    return ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget(), events_since="2026-11-20T10:01:00Z")


def run(state, mode):
    cluster = build(state, mode)
    tools = tools_for(cluster)
    d = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    obj = d.object or {}
    key = (d.cause_category, obj.get("kind"), obj.get("name"))
    other = tools_for(cluster)
    model = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    CodeSopAgent(model).diagnose("check", NS, other)
    text = model.seen[0][-1]["content"]
    return {
        "cases": 1,
        "expected_pair": int(key == EXPECTED[state]),
        "runtime_claim": int("运行时" in d.cause),
        "unresolved": int(d.status == "undetermined"),
        "probe_shown": int("probe failed: AUTH failed" in text),
        "leak": int("private-extra" in text),
        "rule_reads": tools.budget.tool_calls,
        "agent_reads": other.budget.tool_calls,
        "scripted_replies": other.budget.model_calls,
    }


def collect():
    result = {}
    for state in STATES:
        group = Counter()
        for mode in NOISE:
            group.update(run(state, mode))
        result[state] = group
    group = Counter()
    for mode in VALID:
        group.update(run("redis_runtime_auth", mode))
    result["supported"] = group
    return result


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
