"""Compare the same final claims directly and after a scripted handoff to free investigation."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_worker_sampling_replay import CAUSE, NAMES, SETTING, SYMPTOM, cluster_for

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

INCOMPLETE = ("fast_peer", "started", "mixed", "missing", "malformed", "no_cpu", "additional_error")
PATHS = ("direct", "submit", "text", "cache", "rejected", "unrelated")
CLAIMS = ("clear", "delay")
TARGET = {"kind": "Deployment", "name": "worker", "namespace": NS}


def conclusion(kind):
    if kind == "clear":
        return {"status": "no_fault_found", "cause_category": "no_fault"}
    if kind == "pending":
        return {"status": "undetermined", "cause_category": "other", "unknowns": ["more evidence"]}
    return {
        "status": "root_cause_found",
        "cause_category": CAUSE,
        "object": TARGET,
        "evidence": [SETTING if kind == "delay" else "PROCESSING_DELAY_MS=9999"],
    }


def call(name, arguments):
    return ChatResult("", [{"name": name, "arguments": arguments, "id": name}])


def trial(mode, path, claim):
    cluster = cluster_for(mode, 0)
    if mode == "additional_error":
        cluster.logs[NAMES[3]].append('{"phase":"failed","detail":"offline"}')
    answer = conclusion(claim)
    if path == "direct":
        script = [ChatResult(json.dumps(answer))]
    else:
        first = {"decision": "investigate"} if path == "investigate" else conclusion("pending")
        script = [ChatResult(json.dumps(first))]
        if path == "cache":
            script.append(call("get_logs", {"pod": NAMES[0]}))
        if path == "rejected":
            script.append(call("get_logs", {"pod": NAMES[0], "previous": "false"}))
        if path == "unrelated":
            script.append(call("get_pod", {"name": "api-6c9f-a"}))
        if path == "text":
            script.extend([ChatResult("checking"), ChatResult(json.dumps(answer))])
        else:
            script.append(call("submit_diagnosis", answer))
    model = FakeLLM(script)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    result = CodeSopAgent(model).diagnose(SYMPTOM, NS, tools)
    if model.script or result.stop_reason not in ("submitted", "answered_without_tool"):
        raise ValueError("unexpected model path")
    return result, tools


def report():
    groups = {}
    for path in (*PATHS, "investigate"):
        for mode in (*INCOMPLETE, "rotate") if path != "investigate" else ("started",):
            for claim in CLAIMS:
                group = "supported" if mode == "rotate" and claim == "delay" else path
                result, tools = trial(mode, path, claim)
                d = result.diagnosis
                groups.setdefault(group, Counter()).update(
                    cases=1,
                    clear=int(d.status == "no_fault_found"),
                    positive=int(d.status == "root_cause_found"),
                    pending=int(d.status == "undetermined"),
                    scripted=tools.budget.model_calls,
                    reads=len(tools.runner.calls),
                    calls=tools.budget.tool_calls,
                    duplicates=tools.budget.duplicate_calls,
                    cited=int(
                        d.status == "root_cause_found"
                        and SETTING in d.evidence
                        and NAMES[0] in repr(d.evidence)
                    ),
                )
    return groups


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
