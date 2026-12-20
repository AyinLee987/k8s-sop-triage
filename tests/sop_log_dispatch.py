"""Replay identical intents through a text tool loop or a code SOP handoff."""

from __future__ import annotations

import json
from collections import Counter
from itertools import product

from fake_cluster import NS
from sop_container_logs import DEFAULT, reader
from sop_container_replay import cluster

from triage.agents import CodeSopAgent, TextSopAgent
from triage.llm import ChatResult, FakeLLM
from triage.redecision import require


def call(name, **args):
    return ChatResult("", [{"id": name, "name": name, "arguments": args}])


def trial(app, handoff, direct, previous, default, spec_first):
    c, pod = cluster(app, "REDIS_HOST", True, spec_first, True)
    p = c.pods[pod]
    p["metadata"]["annotations"] = {DEFAULT: "helper"} if default else {}
    next(s for s in p["status"]["containerStatuses"] if s["name"] == app)["ready"] = False
    error = c.logs[pod][0]
    main = error if direct else "service ready"
    helper = "helper ready" if direct else error
    c.logs[pod] = ["now " + main]
    c.prev_logs[pod] = ["past " + main]
    tools = reader(c, pod, ["now " + helper], ["past " + helper])
    args = {"pod": pod, "previous": previous, "tail": 60}
    request = call("get_logs", **args)
    model = FakeLLM(
        [
            ChatResult('{"status":"undetermined"}') if handoff else call("overview"),
            request,
            call("submit_diagnosis", status="undetermined"),
        ]
    )
    agent = CodeSopAgent(model) if handoff else TextSopAgent(model)
    result = agent.diagnose("check", NS, tools)
    require(result.stop_reason == "submitted" and len(model.seen) == 3)
    require(request.tool_calls[0]["arguments"] == args)
    last = model.seen[-1][-1]
    require(last["role"] == "tool" and last["tool_call_id"] == "get_logs")
    answer = json.loads(last["content"])
    require(answer["pod"] == pod and answer["previous"] is previous)
    (line,) = answer["lines"]
    require(line.startswith("past " if previous else "now "))
    calls = [a for a in tools.runner.calls if "logs" in a and pod in a]
    return {
        "named": answer.get("container") == app,
        "signal": "ConnectionError" in line,
        "correct": ("ConnectionError" in line) == direct,
        "reads": len(calls),
        "cached": tools.budget.duplicate_calls,
    }


def run():
    results = {}
    for app, handoff, direct, previous, default, decl in product(("api", "worker"), *(5 * [(False, True)])):
        path = ("free" if handoff else "text") + ("_previous" if previous else "_current")
        sample = results.setdefault(path, Counter())
        sample["cases"] += 1
        sample.update(trial(app, handoff, direct, previous, default, decl))
    return results


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
