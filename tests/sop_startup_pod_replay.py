"""Match a worker failure to the Pod spec independently of the latest template."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster
from sop_startup_replay import EXEC, MODULE, POD, SUPPORTED

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

HELD = (
    "missing",
    "empty",
    "other_command",
    "other_args",
    "shell",
    "image_default",
    "other_container",
    "sidecar",
    "no_controller",
    "two_owners",
    "prefix",
    "missing_count",
    "state",
    "deleting",
)
TARGET = {"kind": "Deployment", "name": "worker", "namespace": NS}


def citations(state):
    if state == "command":
        return ["command=python -m app.workers", "Pod/" + POD + " " + MODULE]
    if state == "start_error":
        return ["command=python3.11 -m app.worker", "Pod/" + POD + " " + EXEC]
    raise ValueError("unexpected fixture")


def setup(state, case):
    cluster = FakeCluster(state)
    pod = cluster.pods[POD]
    meta = pod["metadata"]
    meta["ownerReferences"][0]["controller"] = True
    spec = pod["spec"]
    containers = deepcopy(cluster.deploys["worker"]["spec"]["template"]["spec"]["containers"])
    spec["containers"] = containers
    worker = containers[0]
    status = pod["status"]["containerStatuses"][0]
    if case == "missing":
        del spec["containers"]
    elif case == "empty":
        spec["containers"] = []
    elif case == "other_command":
        worker["command"] = ["python", "-m", "app.worker"]
    elif case == "other_args":
        worker["args"] = ["--extra=private_marker"]
    elif case == "shell":
        worker["command"] = ["sh", "-c", "echo private_marker"]
    elif case == "image_default":
        del worker["command"]
    elif case == "other_container":
        worker["name"] = "other"
    elif case == "sidecar":
        containers.append({"name": "sidecar"})
    elif case == "no_controller":
        meta["ownerReferences"][0]["controller"] = False
    elif case == "two_owners":
        meta["ownerReferences"].append({"kind": "ReplicaSet", "name": "worker-older"})
    elif case == "prefix":
        meta["ownerReferences"][0]["name"] = "worker-neighbor"
    elif case == "missing_count":
        del status["restartCount"]
    elif case == "state":
        status["state"]["terminated"] = {"reason": "Completed"}
    elif case == "deleting":
        meta["deletionTimestamp"] = "2026-11-20T10:04:00Z"
    elif case != "match":
        raise ValueError("unsupported Pod control")
    return cluster


def proposal(state):
    return {
        "status": "root_cause_found",
        "cause_category": "wrong_command",
        "object": dict(TARGET),
        "evidence": citations(state),
    }


def run(state, case, model):
    cluster = setup(state, case)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    fake = FakeLLM([ChatResult(json.dumps(proposal(state)))])
    actor = CodeSopAgent(fake) if model else RuleBaselineAgent()
    result = actor.diagnose("check", NS, tools)
    if result.notes or tools.budget.model_calls != int(model):
        raise ValueError("unexpected fallback")
    return result.diagnosis, tools, fake.seen


def report():
    out = {}
    for model in (False, True):
        for label, cases in (("supported", ("match",)), ("held", HELD)):
            counts = Counter()
            for state in SUPPORTED:
                for case in cases:
                    ans, tools, seen = run(state, case, model)
                    counts.update(
                        cases=1,
                        calls=tools.budget.tool_calls,
                        reads=len(tools.runner.calls),
                        scripted=tools.budget.model_calls,
                        overview_chars=tools.trace.events[0]["chars"],
                        attributed=int(
                            ans.status == "root_cause_found" and ans.cause_category == "wrong_command"
                        ),
                        held=int(ans.status == "undetermined"),
                        disclosed=int("private_marker" in repr((ans, tools._cache, seen))),
                    )
            out[label + ("_code" if model else "_rule")] = counts
    return out


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
