"""Compare equal worker observations against different deployment evidence, offline."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

POD = "worker-7d4b-a"
DELAY, CPU = "processing_too_slow", "cpu_limit_too_low"
SUPPORTED = {"delay": DELAY, "cpu": CPU, "fraction": CPU}
HELD = (
    "baseline",
    "reference",
    "invalid",
    "small",
    "too_large",
    "unrelated",
    "elapsed_short",
    "both",
    "ambiguous",
    "rollout",
    "namespace",
    "identity",
    "extra_container",
    "unavailable",
    "truncated",
    "bad_cpu",
    "different_container",
)


def build(mode):
    cluster = FakeCluster("healthy")
    cluster.logs[POD] = ['{"phase":"committed","elapsed_ms":7500}']
    spec = cluster.deploys["worker"]["spec"]["template"]["spec"]
    container = spec["containers"][0]
    env = container["env"]

    def delay(value):
        env.append({"name": "PROCESSING_DELAY_MS", "value": value})

    if mode == "reference":
        env.append(
            {
                "name": "PROCESSING_DELAY_MS",
                "valueFrom": {"configMapKeyRef": {"name": "configured", "key": "delay"}},
            }
        )
    elif mode == "unrelated":
        env.append({"name": "RECLAIM_IDLE_MS", "value": "15000"})
    elif mode in ("invalid", "small", "too_large", "elapsed_short"):
        delay({"invalid": "unknown", "small": "300", "too_large": "10001", "elapsed_short": "10000"}[mode])
    elif mode not in ("baseline", "cpu", "fraction"):
        delay("7000")
    if mode == "ambiguous":
        delay("7000")
    if mode in ("both", "cpu", "fraction", "bad_cpu"):
        container["resources"]["limits"]["cpu"] = {"fraction": "0.05", "bad_cpu": "-1m"}.get(mode, "30m")
    if mode == "different_container":
        container["name"] = "sidecar"
    if mode == "extra_container":
        spec["containers"].append({**deepcopy(container), "name": "sidecar"})
    if mode == "rollout":
        cluster.deploys["worker"]["status"]["updatedReplicas"] = 0
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    read = tools.get_workload

    def workload(*args, **kwargs):
        current = read(*args, **kwargs)
        if current.get("name") == "worker":
            if mode == "unavailable":
                return {"error": "kubectl_failed"}
            if mode == "namespace":
                return {**current, "namespace": "different"}
            if mode == "identity":
                return {**current, "name": "api"}
            if mode == "truncated":
                return {**current, "truncated": True}
        return current

    tools.get_workload = workload
    return tools


def run(mode, model=False):
    tools = build(mode)
    category = SUPPORTED.get(mode, DELAY)
    payload = {
        "status": "root_cause_found",
        "cause_category": category,
        "object": {"kind": "Deployment", "name": "worker", "namespace": NS},
        "evidence": [
            "limits.cpu=0.05"
            if mode == "fraction"
            else "limits.cpu=30m"
            if category == CPU
            else "PROCESSING_DELAY_MS=7000"
        ],
    }
    fixed = FakeLLM([ChatResult(json.dumps(payload))])
    actor = CodeSopAgent(fixed) if model else RuleBaselineAgent()
    result = actor.diagnose("check", NS, tools).diagnosis
    return result, tools


def report():
    summary = {}
    for label, modes in (("supported", SUPPORTED), ("held", HELD)):
        for model in (False, True):
            counts = Counter(cases=len(modes))
            for mode in modes:
                result, tools = run(mode, model)
                counts["unknown"] += result.status == "undetermined"
                counts["attributed"] += result.status == "root_cause_found"
                counts["matched"] += result.cause_category == SUPPORTED.get(mode)
                counts["calls"] += tools.budget.tool_calls
                counts["simulated_judgments"] += tools.budget.model_calls
            summary[label + ("_code" if model else "_rule")] = counts
    return summary


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
