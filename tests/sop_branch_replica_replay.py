"""Track which replica each diagnostic actually asks about when a rollout has two failure modes."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

BRANCHES = ("image", "mount", "crash")
APPS = ("api", "worker")
WAIT = {"image": "ErrImageNeverPull", "mount": "ContainerCreating"}


def waiting(pod, reason, restarts=0):
    container = pod["status"]["containerStatuses"][0]
    container.update(ready=False, restartCount=restarts, state={"waiting": {"reason": reason}})


def make(app, branch, reverse=False, mixed=True):
    cluster = FakeCluster("healthy")
    target = "api-6c9f-b" if app == "api" else "worker-7d4b-a"
    pod = cluster.pods[target]
    peer = target[:-1] + "x"
    other = deepcopy(pod)
    other["metadata"]["name"] = peer
    cluster.pods[peer] = other
    deployment = cluster.deploys[app]
    deployment["spec"]["replicas"] += 1
    if branch == "crash":
        pod["status"]["containerStatuses"][0].update(
            restartCount=1, lastState={"terminated": {"reason": "OOMKilled", "exitCode": 137}}
        )
        if mixed:
            waiting(other, "CreateContainerConfigError")
    else:
        waiting(pod, WAIT[branch])
        if mixed:
            waiting(other, "CrashLoopBackOff", 12)
    if branch == "mount":
        cluster._ev(target, "FailedMount", "couldn't find key APP_KEY in ConfigMap app-config")
    else:
        cluster._ev(target, "BackOff", "selected replica event")
    if reverse:
        cluster.pods = dict(reversed(list(cluster.pods.items())))
    return cluster, target


def trial(app, branch, reverse, mixed, code):
    cluster, target = make(app, branch, reverse, mixed)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    model = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    agent = CodeSopAgent(model) if code else RuleBaselineAgent()
    result = agent.diagnose("check", NS, tools)
    events = [e["args"]["object_name"] for e in tools.trace.events if e.get("name") == "get_events"]
    logs = [e["args"]["pod"] for e in tools.trace.events if e.get("name") == "get_logs"]
    visible = (
        code
        and ("couldn't find key APP_KEY" if branch == "mount" else "selected replica event")
        in model.seen[0][-1]["content"]
    )
    return result.diagnosis, tools, events == [target], logs == ([target] if branch == "crash" else []), visible


def report():
    rows = {}
    for app, branch, reverse, mixed, code in product(
        APPS, BRANCHES, (False, True), (False, True), (False, True)
    ):
        d, t, events, logs, visible = trial(app, branch, reverse, mixed, code)
        row = rows.setdefault("mixed" if mixed else "control", {}).setdefault(
            "code" if code else "rule", Counter()
        )
        row.update(
            cases=1,
            event_target=int(events),
            correct_reads=int(events and logs),
            visible=int(visible),
            mount_found=int(
                branch == "mount"
                and d.cause_category == "invalid_config_value"
                and (d.object or {}).get("name") == "app-config"
            ),
            image_signal=int(branch == "image" and "ErrImageNeverPull" in repr(d.evidence)),
            scripted=t.budget.model_calls,
            calls=t.budget.tool_calls,
            reads=len(t.runner.calls),
        )
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
