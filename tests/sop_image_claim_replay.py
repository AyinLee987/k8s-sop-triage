"""Script the same image claims before and after a free investigation handoff."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_image_binding_replay import APPS, setup

from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM

MODES = ("proxy", "proxy_first", "old")
CHANGES = ("correct", "known", "invented", "container", "name", "namespace", "signal", "missing", "clear")


def claim(app, mode, pod, change):
    proxy = mode.startswith("proxy")
    name = "proxy" if proxy else app
    ref = "mesh-proxy:v2" if proxy else "old-release:v8"
    target = {"kind": "Deployment" if proxy else "Pod", "name": app if proxy else pod, "namespace": NS}
    lines = [f"Pod/{pod} container={name}", f"image={ref}", "waiting=ErrImageNeverPull"]
    if change == "clear":
        return {"status": "no_fault_found", "cause_category": "no_fault"}
    if change == "known":
        lines[1] = "image=tiktok-k8s-lab:v1"
        target.update(kind="Deployment", name=app)
    if change == "invented":
        lines[1] = "image=invented:v7"
    if change == "container":
        lines[0] = f"Pod/{pod} container=other"
    if change == "name":
        target["name"] = "different"
    if change == "namespace":
        target["namespace"] = "different"
    if change == "signal":
        lines[2] = "waiting=ImagePullBackOff"
    if change == "missing":
        lines.pop(0)
    return {
        "status": "root_cause_found",
        "cause_category": "image_unavailable",
        "object": target,
        "evidence": lines,
        "cause": "unverified narrative",
    }


def trial(app, mode, change, free):
    tools, name = setup(app, mode)
    answer = claim(app, mode, name, change)
    if free:
        script = [
            ChatResult('{"status":"undetermined"}'),
            ChatResult("", [{"name": "submit_diagnosis", "id": "done", "arguments": answer}]),
        ]
    else:
        script = [ChatResult(json.dumps(answer))]
    model = FakeLLM(script)
    result = CodeSopAgent(model).diagnose("image unavailable", NS, tools)
    if model.script or result.stop_reason != "submitted":
        raise ValueError("unexpected turn sequence")
    expected = claim(app, mode, name, "correct")
    return result, tools, expected, model.seen[0][-1]["content"]


def report():
    rows = {}
    for free in (False, True):
        for app in APPS:
            for mode in MODES:
                for change in CHANGES:
                    result, tools, expected, text = trial(app, mode, change, free)
                    d = result.diagnosis
                    key = change if change in ("known", "correct", "clear") else "unsupported"
                    row = rows.setdefault("free" if free else "direct", {}).setdefault(key, Counter())
                    row.update(
                        cases=1,
                        positive=int(d.cause_category == "image_unavailable"),
                        pending=int(d.status == "undetermined"),
                        clear=int(d.status == "no_fault_found"),
                        matched=int(
                            d.object == expected["object"]
                            and all(e in d.evidence for e in expected["evidence"])
                        ),
                        visible=int(all(e in text for e in expected["evidence"])),
                        reads=len(tools.runner.calls),
                        calls=tools.budget.tool_calls,
                        scripted=tools.budget.model_calls,
                    )
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
