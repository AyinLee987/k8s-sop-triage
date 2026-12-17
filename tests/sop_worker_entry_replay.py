"""Isolate the effect of worker entrypoint, log coverage and workload identity."""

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

_POD = "worker-5f1c-a"
_SERVER = ["python", "-m", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
_OTHER = ["uvicorn", "application"]
_DEFAULT = ["python", "-m", "app.worker"]
SUPPORTED = ("web", "direct")
HELD = (
    "missing",
    "empty",
    "omitted",
    "other",
    "unknown_args",
    "extra_args",
    "no_command",
    "wrapper",
    "claimed",
    "ack",
    "committed",
    "duplicate",
    "other_namespace",
    "not_worker",
    "bad_container",
    "rollout",
    "truncated",
    "unavailable",
)


def setup(case):
    cluster = FakeCluster("worker_uvicorn")
    spec = cluster.deploys["worker"]["spec"]["template"]["spec"]
    worker = spec["containers"][0]
    if case == "direct":
        worker["command"] = list(_OTHER)
    elif case == "missing":
        del cluster.logs[_POD]
    elif case == "empty":
        cluster.logs[_POD] = []
    elif case == "omitted":
        cluster.logs[_POD].insert(0, "x" * 6200)
    elif case == "other":
        worker["command"] = ["other-command"]
    elif case == "unknown_args":
        worker.update(command=list(_DEFAULT), args=["unverified-argument"])
    elif case == "extra_args":
        worker["args"] = ["unverified-argument"]
    elif case == "no_command":
        worker.pop("command")
    elif case == "wrapper":
        worker["command"] = ["sh", "-c", "python -m app.worker"]
    elif case in ("claimed", "ack", "committed"):
        phase = "acked" if case == "ack" else case
        cluster.logs[_POD].append(json.dumps({"phase": phase, "elapsed_ms": 12}))
    elif case == "duplicate":
        spec["containers"].append(deepcopy(worker))
    elif case == "bad_container":
        worker["name"] = "not-worker"
    elif case == "baseline":
        return FakeCluster("healthy")
    elif case not in ("web", "not_worker", "other_namespace", "rollout", "truncated", "unavailable"):
        raise ValueError("unsupported case")
    return cluster


def run(case, *, reply=None):
    cluster = setup(case)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    fetch = tools.get_workload

    def read(*args, **kwargs):
        result = fetch(*args, **kwargs)
        if result.get("name") == "worker":
            if case == "not_worker":
                return {**result, "name": "api"}
            if case == "other_namespace":
                return {**result, "namespace": "other"}
            if case == "rollout":
                return {**result, "updated": 0}
            if case == "truncated":
                return {**result, "truncated": True}
            if case == "unavailable":
                return {"error": "forbidden"}
        return result

    tools.get_workload = read
    command = _OTHER if case == "direct" else _SERVER
    selected = {
        "status": "root_cause_found",
        "cause_category": "wrong_command",
        "cause": "web process",
        "object": {"kind": "Deployment", "name": "worker", "namespace": NS},
        "evidence": ["command=" + " ".join(command)],
    }
    if reply == "other_object":
        selected["object"]["name"] = "api"
    if reply == "bad_evidence":
        selected["evidence"] = ["unverified"]
    if reply == "status":
        selected = {"status": "no_fault_found", "cause_category": "no_fault"}
    if reply == "decision":
        selected = {"decision": "no_fault"}
    fixed = FakeLLM([ChatResult(json.dumps(selected))])
    actor = CodeSopAgent(fixed) if reply else RuleBaselineAgent()
    answer = actor.diagnose("check", NS, tools)
    if answer.notes or tools.budget.model_calls != int(bool(reply)):
        raise ValueError("unexpected fallback or calls")
    return answer.diagnosis, tools


def report():
    output = {}
    for group, cases in (("supported", SUPPORTED), ("held", HELD), ("baseline", ("baseline",))):
        for label, reply in (
            ("rule", None),
            ("code", "wrong_command"),
            ("clean_status", "status"),
            ("clean_decision", "decision"),
        ):
            counts = Counter()
            for case in cases:
                answer, tools = run(case, reply=reply)
                counts.update(
                    cases=1,
                    calls=tools.budget.tool_calls,
                    reads=len(tools.runner.calls),
                    scripted=tools.budget.model_calls,
                    wrong_command=int(
                        answer.cause_category == "wrong_command" and answer.status == "root_cause_found"
                    ),
                    clean=int(answer.status == "no_fault_found"),
                    unknown=int(answer.status == "undetermined"),
                )
            output[group + "_" + label] = counts
    return output


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
