"""Model-selected tool arguments on two diagnosis paths. No external processes or models."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.runner import diagnose_once

POD = "api-6c9f-a"
INVALID = {
    "bad_tail": ("get_logs", {"pod": POD, "tail": "sixty"}),
    "typed_tail": ("get_logs", {"pod": POD, "tail": "60"}),
    "bool_tail": ("get_logs", {"pod": POD, "tail": True}),
    "fraction": ("get_logs", {"pod": POD, "tail": 3.5}),
    "previous": ("get_logs", {"pod": POD, "previous": "false"}),
    "null_flag": ("get_logs", {"pod": POD, "previous": None}),
    "missing_name": ("get_logs", {}),
    "blank": ("get_logs", {"pod": " "}),
    "array": ("get_logs", {"pod": [POD]}),
    "kind": ("get_workload", {"kind": False, "name": "api"}),
    "unspecified": ("get_workload", {"kind": "other", "name": "api"}),
    "namespace": ("overview", {"namespace": []}),
    "namespace_type": ("overview", {"namespace": 1}),
    "service": ("get_service", {"name": {}}),
    "config": ("get_configmap", {"name": []}),
    "pod": ("get_pod", {"name": {}}),
    "events": ("get_events", {"object_name": ["api"]}),
    "unknown_key": ("get_logs", {"pod": POD, "synthetic-field": "unused"}),
}
CONTROLS = {
    "regular": ("get_logs", {"pod": POD, "tail": 60, "previous": False}),
    "large": ("get_logs", {"pod": POD, "tail": 300}),
    "case": ("get_workload", {"kind": "Deployment", "name": "api"}),
    "redis": ("get_service", {"name": "redis"}),
    "namespace_ok": ("overview", {"namespace": NS}),
    "pod_ok": ("get_pod", {"name": POD}),
    "events_ok": ("get_events", {"object_name": "api"}),
    "config_ok": ("get_configmap", {"name": "app-config"}),
}


def prepare(arm, case):
    name, args = {**INVALID, **CONTROLS}[case]
    model = [ChatResult(json.dumps({"decision": "investigate"}))] if arm == "code" else []
    model.extend(
        [
            ChatResult("", [{"id": "read", "name": name, "arguments": args}]),
            ChatResult(
                "",
                [
                    {
                        "id": "final",
                        "name": "submit_diagnosis",
                        "arguments": {"status": "undetermined", "unknowns": ["investigate"]},
                    }
                ],
            ),
        ]
    )
    return FakeLLM(model), FakeRunner(FakeCluster("healthy").handle)


def trial(arm, case):
    model, runner = prepare(arm, case)
    record = None
    try:
        record = diagnose_once(arm, model, runner, NS, "test", None, 0, 0, budget_factory=Budget)
        tool_reply = json.loads(model.seen[-1][-1]["content"])
        state = tool_reply.get("error", "returned")
    except (ValueError, TypeError, AttributeError):
        state = "crash"
    return {
        "result": state,
        "reads": len(runner.calls),
        "requests": len(model.seen),
        "previous": any("--previous" in c for c in runner.calls),
        "recorded": record is not None,
    }


def repair(arm):
    model, runner = prepare(arm, "previous")

    def adjust(messages):
        reply = json.loads(messages[-1]["content"])
        if reply.get("error") == "bad_arguments" and "previous" in reply.get("message", ""):
            return ChatResult(
                "",
                [{"id": "fixed", "name": "get_logs", "arguments": {"pod": POD, "previous": False, "tail": 10}}],
            )
        return ChatResult(
            "", [{"id": "final", "name": "submit_diagnosis", "arguments": {"status": "undetermined"}}]
        )

    model.script.insert(-1, adjust)
    record = diagnose_once(arm, model, runner, NS, "test", None, 0, 0, budget_factory=Budget)
    return {
        "old": sum("--previous" in c for c in runner.calls),
        "corrected": sum(POD in c and "--tail=10" in c and "--previous" not in c for c in runner.calls),
        "requests": record["budget"]["model_calls"],
        "reads": len(runner.calls),
        "steps": sum(e["type"] == "tool_rejected" for e in record["trace"]),
    }


def collect():
    return {arm: {case: trial(arm, case) for case in (*INVALID, *CONTROLS)} for arm in ("text", "code")}


if __name__ == "__main__":
    print(
        json.dumps(
            {"cases": collect(), "repair": {arm: repair(arm) for arm in ("text", "code")}}, sort_keys=True
        )
    )
