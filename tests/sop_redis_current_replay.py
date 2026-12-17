"""Do old readiness warnings displace a competing, currently observed fault?"""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, T1, FakeCluster
from sop_redis_event_replay import tools_for

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.llm import ChatResult, FakeLLM

COMPETING = {
    "redis_data_full": "dependency_memory_full",
    "redis_cpu": "cpu_limit_too_low",
    "secret_rotated": "dependency_auth_failed",
}
OLD = (
    "prior",
    "prior_ns",
    "absent",
    "invalid",
    "reverse",
    "missing",
    "other",
    "sidecar",
    "waiting",
    "finished",
)
GOOD = ("plain", "equal", "earlier", "offset")
WARNING = "Readiness probe failed: AUTH failed"


def fixture(mode):
    if mode in COMPETING:
        c = FakeCluster(mode)
        c._ev("redis-0", "Unhealthy", WARNING)
        return c
    c = FakeCluster("redis_runtime_auth")
    rows = c.pods["redis-0"]["status"]["containerStatuses"]
    status = rows[0]
    if mode == "plain":
        return c
    status["restartCount"] = 1
    starts = {
        "prior": "2026-11-20T10:06:00Z",
        "prior_ns": "2026-11-20T10:05:00.000000001Z",
        "equal": T1,
        "earlier": "2026-11-20T10:04:59.999999999Z",
        "offset": "2026-11-20T18:04:59+08:00",
        "invalid": "not-a-time",
        "reverse": "2026-11-20T09:59:59Z",
    }
    if mode in starts:
        status["state"]["running"]["startedAt"] = starts[mode]
    elif mode == "missing":
        status["state"] = {}
    elif mode == "absent":
        status["state"] = {"running": {}}
    elif mode == "other":
        status["name"] = "sidecar"
    elif mode == "sidecar":
        rows.append({**deepcopy(status), "name": "sidecar", "ready": True})
    elif mode == "waiting":
        status["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}
    elif mode == "finished":
        status["state"] = {"terminated": {"exitCode": 0}}
    else:
        raise ValueError("unknown probe example")
    return c


def run(mode):
    c = fixture(mode)
    rule = tools_for(c)
    d = RuleBaselineAgent().diagnose("check", NS, rule).diagnosis
    tools = tools_for(c)
    model = FakeLLM([ChatResult('{"status":"no_fault_found","cause_category":"no_fault"}')])
    CodeSopAgent(model).diagnose("check", NS, tools)
    text = model.seen[0][-1]["content"]
    return {
        "cases": 1,
        "runtime": int("运行时" in d.cause and d.status == "root_cause_found"),
        "unresolved": int(d.status == "undetermined"),
        "competing": int(mode in COMPETING and d.cause_category == COMPETING[mode]),
        "shown": int(WARNING in text),
        "occurrences": text.count(WARNING),
        "rules": rule.budget.tool_calls,
        "tools": tools.budget.tool_calls,
        "replies": tools.budget.model_calls,
    }


def collect():
    result = {}
    for group, modes in (
        ("prior_or_uncertain", OLD),
        ("ready_with_other_symptom", COMPETING),
        ("supported", GOOD),
    ):
        stats = Counter()
        for mode in modes:
            stats.update(run(mode))
        result[group] = stats
    return result


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
