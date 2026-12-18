"""Rotate a single slow commit across replicas. The scripted reader only sees the usual model prompt."""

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

CAUSE = "processing_too_slow"
SETTING = "PROCESSING_DELAY_MS=10000"
SYMPTOM = "worker 消费积压"
NAMES = tuple("worker-7d4b-" + i for i in "abcde")
SLOW = '{"phase":"committed","elapsed_ms":10003,"unique_commit":true}'
RANGES = {"rotate": range(4), "legacy": range(4), "fast_peer": range(3), "normal": range(4)}
OTHER = ("started", "missing", "malformed", "short", "no_cpu", "mixed", "rollout", "five")


def cluster_for(mode, index):
    cluster = FakeCluster("healthy" if mode == "normal" else "worker_slow")
    count = 5 if mode == "five" else 4
    worker = cluster.deploys["worker"]
    worker["spec"]["replicas"] = count
    worker["status"].update(readyReplicas=count, availableReplicas=count, updatedReplicas=count)
    template = worker["spec"]["template"]["spec"]["containers"][0]
    for name in NAMES[:count]:
        pod = deepcopy(cluster.pods[NAMES[0]])
        pod["metadata"]["name"] = name
        cluster.pods[name] = pod
        cluster.logs[name] = ['{"phase":"started"}']
    if mode == "normal":
        cluster.logs[NAMES[index]].append(SLOW.replace("10003", "320"))
    elif mode == "legacy":
        cluster.logs[NAMES[index]].append(SLOW.replace("phase", "event"))
    elif mode != "started":
        cluster.logs[NAMES[index]].append(SLOW)
    if mode == "fast_peer":
        cluster.logs[NAMES[3]].append(SLOW.replace("10003", "400"))
    if mode == "missing":
        del cluster.logs[NAMES[3]]
    if mode == "malformed":
        cluster.logs[NAMES[3]] = [SLOW.replace("10003", '"10003"')]
    if mode == "short":
        cluster.logs[NAMES[3]] = [SLOW.replace("10003", "9999.999")]
    if mode == "no_cpu":
        template["resources"]["limits"]["cpu"] = "30m"
    if mode == "mixed":
        cluster.pods[NAMES[3]]["spec"]["containers"][0]["env"][-1]["value"] = "7000"
    if mode == "rollout":
        worker["status"]["updatedReplicas"] = 3
    return cluster


def reader(messages):
    text = messages[-1]["content"]
    answer = {"status": "no_fault_found", "cause_category": "no_fault"}
    if all(value in text for value in (SETTING, "committed", "elapsed_ms", "耗时异常的日志")):
        answer = {
            "status": "root_cause_found",
            "cause_category": CAUSE,
            "object": {"kind": "Deployment", "name": "worker", "namespace": NS},
            "evidence": [SETTING],
        }
    return ChatResult(json.dumps(answer))


def run(cluster, code, *, symptom=SYMPTOM, cap=25):
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget(max_tool_calls=cap))
    model = FakeLLM([reader])
    agent = CodeSopAgent(model) if code else RuleBaselineAgent()
    decision = agent.diagnose(symptom, NS, tools).diagnosis
    return decision, tools, model


def report():
    output = {}
    for group, modes in [
        *((key, [(key, i) for i in indices]) for key, indices in RANGES.items()),
        ("incomplete", [(mode, 3) for mode in OTHER]),
    ]:
        for code in (False, True):
            row = output.setdefault(group, {}).setdefault("code" if code else "rule", Counter())
            for mode, index in modes:
                decision, tools, model = run(cluster_for(mode, index), code)
                row.update(
                    cases=1,
                    positive=int(
                        decision.cause_category == CAUSE
                        and decision.status == "root_cause_found"
                        and (decision.object or {}).get("name") == "worker"
                    ),
                    clear=int(decision.status == "no_fault_found"),
                    pending=int(decision.status == "undetermined"),
                    reads=len(tools.runner.calls),
                    calls=tools.budget.tool_calls,
                    duplicates=tools.budget.duplicate_calls,
                    scripted=len(model.seen),
                    fourth=sum(
                        e.get("name") == "get_logs" and e["args"]["pod"] == NAMES[3] for e in tools.trace.events
                    ),
                )
    return output


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
