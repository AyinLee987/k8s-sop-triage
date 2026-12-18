"""Check the model's longer worker log read against the exact prefix of the investigation."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_worker_sampling_replay import NAMES, SLOW, SYMPTOM, cluster_for
from sop_worker_submission_replay import call, conclusion

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

VALID = ("older_slow", "older_activity", "same")
BLOCKED = ("fast", "bad", "error", "clipped", "rotated", "changed", "other", "short", "missing")


def trial(mode, index, claim="delay"):
    cluster = cluster_for("rotate", 0)
    name = NAMES[index]
    lines = cluster.logs[name]
    lines[:0] = ['{"phase":"claimed"}'] * (60 - len(lines))
    if mode == "older_slow":
        lines.insert(0, SLOW.replace("10003", "10011"))
    elif mode == "older_activity":
        lines.insert(0, '{"phase":"acked"}')
    elif mode == "fast":
        lines.insert(0, SLOW.replace("10003", "400"))
    elif mode == "bad":
        lines.insert(0, SLOW.replace("10003", '"10003"'))
    elif mode == "error":
        lines.insert(0, '{"event":"redis_retry"}')
    elif mode == "clipped":
        lines.insert(0, "x" * 7000)
    elif mode == "other":
        name = "worker-7d4b-unknown"
        cluster.logs[name] = [SLOW]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())

    def expand(messages):
        if mode == "rotated":
            lines.append('{"phase":"acked"}')
        if mode == "changed":
            lines[-1] = '{"phase":"started","detail":"changed"}'
        if mode == "missing":
            del cluster.logs[name]
        return call("get_logs", {"pod": name, "tail": 30 if mode == "short" else 120})

    model = FakeLLM(
        [ChatResult(json.dumps(conclusion("pending"))), expand, call("submit_diagnosis", conclusion(claim))]
    )
    result = CodeSopAgent(model).diagnose(SYMPTOM, NS, tools)
    if len(model.seen) != 3 or result.stop_reason != "submitted":
        raise ValueError("unexpected handoff")
    return result, tools


def report():
    rows = {}
    for group, modes in (("compatible", VALID), ("conflict", BLOCKED)):
        for mode in modes:
            for index in range(4):
                result, tools = trial(mode, index)
                d = result.diagnosis
                row = rows.setdefault(group, Counter())
                row.update(
                    cases=1,
                    confirmed=int(d.status == "root_cause_found"),
                    pending=int(d.status == "undetermined"),
                    scripted=tools.budget.model_calls,
                    reads=len(tools.runner.calls),
                    calls=tools.budget.tool_calls,
                )
    return rows


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
