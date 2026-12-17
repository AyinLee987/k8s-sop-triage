"""Check the claim that only newer API Pods see authentication failures."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, T1, FakeCluster
from sop_redis_clear_replay import WRONG, script
from sop_redis_event_replay import tools_for

from triage.agents import CodeSopAgent, RuleBaselineAgent
from triage.llm import FakeLLM

OLD = "api-6c9f-a"
SECOND = "api-6c9f-b"
NEW = "api-9b2c-c"
NOW = "2026-11-20T10:05:10+00:00"
PAIRS = ("same", "offset", "earlier", "edge", "buffered", "second")
CONTROLS = (
    "outside",
    "before",
    "same_age",
    "no_new_time",
    "malformed",
    "duplicate",
    "conflict",
    "foreign",
    "connection",
    "quiet",
    "missing",
    "no_old_time",
    "restart_after",
    "wrong_phase",
)
TIMES = {
    "offset": "2026-11-20T18:05:10+08:00",
    "earlier": "2026-11-20T10:05:05.000001+00:00",
    "edge": "2026-11-20T10:06:10Z",
    "outside": "2026-11-20T10:06:10.000000001Z",
    "before": "2026-11-20T10:04:59.999999999Z",
    "malformed": "2026-11-20 10:05:10",
}


def event(stamp=NOW, **kwargs):
    fields = {
        "phase": "redis_unavailable",
        "error_type": "AuthenticationError",
        "event_id": None,
        "elapsed_ms": 0,
        "consumer": None,
        **kwargs,
    }
    if stamp is not None:
        fields["time"] = stamp
    return json.dumps(fields)


def fixture(case, branch=False):
    cluster = FakeCluster("secret_rotated")
    if not branch:
        cluster.pods[NEW]["status"]["containerStatuses"][0]["ready"] = True
    cluster.logs[NEW] = [event(None if case == "no_new_time" else NOW)]
    old = SECOND if case == "second" else OLD
    status = cluster.pods[old]["status"]["containerStatuses"][0]
    if case == "same_age":
        cluster.pods[old]["metadata"]["creationTimestamp"] = T1
        status["state"]["running"]["startedAt"] = T1
    if case == "restart_after":
        status["state"]["running"]["startedAt"] = "2026-11-20T10:05:11Z"
    if case == "quiet":
        return cluster
    if case == "missing":
        del cluster.logs[old]
        return cluster
    if case == "foreign":
        old = "worker-7d4b-a"
    row = event(TIMES.get(case, NOW))
    if case == "duplicate":
        row = row[:-1] + ', "time":"' + NOW + '"}'
    elif case == "conflict":
        row = event(event="done")
    elif case == "connection":
        row = event(error_type="ConnectionError")
    elif case == "no_old_time":
        row = event(None)
    elif case == "wrong_phase":
        row = event(phase="redis_retry")
    cluster.logs[old] = [row]
    if case == "buffered":
        cluster.logs[old].extend([event(error_type="ConnectionError")] * 16)
    return cluster


def run(case, route, branch):
    c = fixture(case, branch)
    reads = tools_for(c)
    rule = RuleBaselineAgent().diagnose("check", NS, reads).diagnosis
    runs = []
    for enabled in (False, True):
        model = FakeLLM(script(route, WRONG))
        tools = tools_for(c)
        result = CodeSopAgent(model, review_redis_auth=enabled).diagnose("check", NS, tools)
        runs.append(
            (result, model.seen, sorted(tools.runner.calls), tools.budget.tool_calls, tools.budget.model_calls)
        )
    a, b = runs
    if a[1:] != b[1:] or a[0].stop_reason != b[0].stop_reason:
        raise ValueError("unequal inputs or counts")
    d = b[0].diagnosis
    old = SECOND if case == "second" else OLD
    both = all("Pod/" + name in str(d.evidence) for name in (old, NEW))
    return {
        "pairs": 1,
        "tools": b[3],
        "replies": b[4],
        "rule_tools": reads.budget.tool_calls,
        "base_secret": int((a[0].diagnosis.object or {}).get("kind") == "Secret"),
        "rule_hold": int(rule.status == "undetermined"),
        "hold": int(d.status == "undetermined"),
        "cited": int(both),
        "rule_secret": int((rule.object or {}).get("kind") == "Secret"),
        "secret": int((d.object or {}).get("kind") == "Secret"),
        "saw_both": int(all(any(name in cmd and "logs" in cmd for cmd in b[2]) for name in (NEW, old))),
    }


def collect():
    out = {}
    for group, branch, modes in (
        ("application", False, PAIRS),
        ("control", False, CONTROLS),
        ("not_ready", True, PAIRS),
    ):
        counters = Counter()
        for case in modes:
            for route in ("direct", "submit"):
                counters.update(run(case, route, branch))
        out[group] = counters
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
