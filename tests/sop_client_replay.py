"""Check the client selected for dependency inspection using only synthetic, fixed replies."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

MODES = ("clean", "unrelated", "missing", "empty", "oversize")
STATES = ("host", "password")


def build(state, mode, worker_first):
    cluster = FakeCluster(state)
    pod = "api-6c9f-a"
    if mode == "unrelated":
        cluster.logs[pod] = ["ERROR missing thumbnail"]
    elif mode == "missing":
        del cluster.logs[pod]
    elif mode == "empty":
        cluster.logs[pod] = []
    elif mode == "oversize":
        cluster.logs[pod] = ["x" * 6200]
    elif mode != "clean":
        raise ValueError("unsupported control")
    if worker_first:
        worker = "worker-7d4b-a"
        cluster.pods = {worker: cluster.pods[worker], **cluster.pods}
    return ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())


def trial(state, mode, worker_first):
    tools = build(state, mode, worker_first)
    model = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    answer = CodeSopAgent(model).diagnose("check", NS, tools).diagnosis
    (ref,) = [e["workload"] for e in tools.trace.events if e["name"] == "app_log_errors"]
    text = model.seen[0][-1]["content"]
    variable = "REDIS_HOST=" if state == "host" else "REDIS_PASSWORD="
    return {
        "worker": int(ref == "Deployment/worker"),
        "override_visible": int(variable in text),
        "read_failure_in_error_lines": int("<kubectl_failed>" in text),
        "unresolved": int(answer.status == "undetermined"),
        "cleared": int(answer.status == "no_fault_found"),
        "calls": tools.budget.tool_calls,
        "models": tools.budget.model_calls,
    }


def report():
    out = {}
    for mode in MODES:
        rows = [trial(state, mode, first) for state in STATES for first in (False, True)]
        out[mode] = {k: sum(r[k] for r in rows) for k in rows[0]}
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
