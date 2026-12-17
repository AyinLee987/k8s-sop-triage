"""Worker startup evidence, separated from arbitrary file and dependency errors."""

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

POD = "worker-7d4b-a"
MODULE = "No module named app.workers"
EXEC = 'exec: "python3.11": executable file not found in $PATH'
SUPPORTED = ("command", "start_error")
HELD = (
    "file",
    "event_file",
    "import",
    "sibling",
    "other_exec",
    "other_module",
    "empty",
    "no_previous",
    "other_namespace",
    "clipped",
    "missing_command",
    "extra",
    "extra_args",
    "extra_container",
    "other_name",
    "running_before",
    "waiting_file",
    "swapped_source",
)


def setup(case):
    missing = case in ("start_error", "other_exec", "waiting_file", "running_before")
    cluster = FakeCluster("start_error" if missing else "command")
    worker = cluster.deploys["worker"]["spec"]["template"]["spec"]["containers"][0]
    status = cluster.pods[POD]["status"]["containerStatuses"][0]
    if case == "file":
        cluster.prev_logs[POD] = ["Configuration file not found"]
    elif case == "event_file":
        cluster.prev_logs[POD] = ["starting"]
        cluster._ev(POD, "Failed", "cache index not found")
    elif case == "import":
        cluster.prev_logs[POD] = ["ModuleNotFoundError: No module named 'redis'"]
    elif case == "sibling":
        cluster.prev_logs[POD] = ["starting"]
        cluster._ev(POD + "-other", "Failed", EXEC)
    elif case == "other_exec":
        status["state"]["waiting"]["message"] = EXEC.replace("python3.11", "other-python")
    elif case == "waiting_file":
        status["state"]["waiting"]["message"] = "config file not found"
    elif case == "running_before":
        status["restartCount"] = 2
        cluster.prev_logs[POD] = ["starting"]
    elif case == "other_module":
        cluster.prev_logs[POD] = ["/usr/local/bin/python: No module named app.payments"]
    elif case == "empty":
        cluster.prev_logs[POD] = []
    elif case == "no_previous":
        del cluster.prev_logs[POD]
    elif case == "missing_command":
        worker.pop("command")
    elif case == "extra":
        worker["command"].append("--arg")
    elif case == "extra_args":
        worker["args"] = ["unverified"]
    elif case == "extra_container":
        cluster.deploys["worker"]["spec"]["template"]["spec"]["containers"].append({"name": "another"})
    elif case == "other_name":
        worker["name"] = "another"
    elif case == "swapped_source":
        cluster.prev_logs[POD] = [EXEC]
    elif case not in (*SUPPORTED, "other_namespace", "clipped"):
        raise ValueError("unknown condition")
    return cluster


def run(case, model=False, *, damage=None):
    cluster = setup(case)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    read = tools.get_workload

    def changed(*a, **kw):
        data = read(*a, **kw)
        if case == "other_namespace":
            return {**data, "namespace": "other"}
        if case == "clipped":
            return {**data, "truncated": True}
        return data

    tools.get_workload = changed
    obj = {"kind": "Deployment", "name": "worker", "namespace": NS}
    proof = (
        ["command=python3.11 -m app.worker", "Pod/" + POD + " " + EXEC]
        if case == "start_error"
        else ["command=python -m app.workers", "Pod/" + POD + " " + MODULE]
    )
    if damage == "object":
        obj["name"] = "api"
    if damage == "wrong_pod":
        proof[1] = proof[1].replace(POD, "worker-peer")
    if damage == "module":
        proof[0] += "-other"
    if damage == "no_proof":
        proof = []
    suggestion = {
        "status": "root_cause_found",
        "cause_category": "wrong_command",
        "object": obj,
        "evidence": proof,
    }
    if damage == "no_fault":
        suggestion = {"status": "no_fault_found", "cause_category": "no_fault"}
    fake = FakeLLM([ChatResult(json.dumps(suggestion))])
    actor = CodeSopAgent(fake) if model else RuleBaselineAgent()
    result = actor.diagnose("check", NS, tools)
    if result.notes or tools.budget.model_calls != int(model):
        raise ValueError("unexpected fallback")
    return result.diagnosis, tools


def report():
    output = {}
    for label, cases in (("supported", SUPPORTED), ("held", HELD)):
        for model in (False, True):
            totals = Counter()
            for case in cases:
                result, tools = run(case, model)
                totals.update(
                    cases=1,
                    calls=tools.budget.tool_calls,
                    reads=len(tools.runner.calls),
                    scripted=tools.budget.model_calls,
                    held=int(result.status == "undetermined"),
                    attributed=int(
                        result.status == "root_cause_found" and result.cause_category == "wrong_command"
                    ),
                )
            output[label + ("_code" if model else "_rule")] = totals
    return output


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
