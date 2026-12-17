"""Offline worker latency controls. Both agents receive the same static Pod logs.

The fake model always says healthy. It is a negative control for the host's
collection and decision boundary, not a model accuracy experiment.
"""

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

WORKER = "worker-7d4b-a"
API = "api-6c9f-a"
FAST = '{"phase":"committed","elapsed_ms":20}'
SLOW = '{"phase":"committed","elapsed_ms":5000}'
BROKEN = '{"phase":"committed","elapsed_ms":1..2}'
SCHEDULES = {
    "supported": (
        (WORKER, [SLOW]),
        (WORKER, ['{"event":"committed","elapsed_ms":5000}']),
        (WORKER, ['{"phase":"committed","elapsed_ms":5e3}']),
        (WORKER, ['{"phase":"committed","detail":{"elapsed_ms":1},"elapsed_ms":5000}']),
        (WORKER, ['{"elapsed_ms":5000,"detail":{"elapsed_ms":1},"phase":"committed"}']),
        (WORKER, [BROKEN, SLOW]),
    ),
    "other": (
        (WORKER, [FAST]),
        (WORKER, ['{"phase":"committed","elapsed_ms":4999.99}']),
        (WORKER, ['{"phase":"committed","elapsed_ms":5000e-3}']),
        (WORKER, ['{"phase":"started","detail":"committed","elapsed_ms":5000}']),
        (WORKER, ['{"phase":"committed","detail":{"elapsed_ms":9000},"elapsed_ms":20}']),
        (WORKER, ['{"phase":"committed","elapsed_ms":20,"detail":{"elapsed_ms":9000}}']),
        (WORKER, ['{"phase":"acked","detail":{"phase":"committed","elapsed_ms":8500}}']),
        (API, [SLOW]),
    ),
    "invalid": (
        (WORKER, [BROKEN]),
        (WORKER, ['{"phase":"committed","elapsed_ms":5000,"elapsed_ms":20}']),
        (WORKER, ['{"phase":"acked","event":"committed","elapsed_ms":5000}']),
        (WORKER, ['{"phase":"committed","elapsed_ms":"5000"}']),
        (WORKER, ['{"phase":"committed","elapsed_ms":1e400}']),
        (WORKER, ['{"phase":"committed","elapsed_ms":-1}']),
    ),
}


def run(group, pod, lines, *, model, counts=None):
    cluster = FakeCluster("healthy")
    cluster.logs[pod] = list(lines)
    if group == "supported":
        container = cluster.deploys["worker"]["spec"]["template"]["spec"]["containers"][0]
        container["env"].append({"name": "PROCESSING_DELAY_MS", "value": "5000"})
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    fixed = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    agent = CodeSopAgent(fixed) if model else RuleBaselineAgent()
    try:
        result = agent.diagnose("check", NS, tools).diagnosis
    finally:
        if counts is not None:
            counts["calls"] += tools.budget.tool_calls
            counts["simulated_judgments"] += tools.budget.model_calls
    return result, tools


def report():
    summary = {}
    for group, cases in SCHEDULES.items():
        for model in (False, True):
            counts = Counter(cases=len(cases), failures=0)
            for pod, lines in cases:
                try:
                    result, tools = run(group, pod, lines, model=model, counts=counts)
                except ValueError as exc:
                    if BROKEN not in lines or "could not convert string to float" not in str(exc):
                        raise
                    counts["failures"] += 1
                    continue
                counts["cleared"] += result.status == "no_fault_found"
                counts["unknown"] += result.status == "undetermined"
                counts["attributed"] += result.cause_category == "processing_too_slow"
                counts["slow_branch"] += any(e["name"] == "slow_processing" for e in tools.trace.events)
            summary[group + ("_code" if model else "_rule")] = counts
    return summary


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
