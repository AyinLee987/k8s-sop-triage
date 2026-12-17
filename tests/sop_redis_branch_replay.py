"""Replay existing verified authentication failures under alternative branch selections."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster
from sop_redis_clear_replay import CLEAR, EXITS, script
from sop_redis_event_replay import tools_for

from triage.agents import CodeSopAgent
from triage.llm import FakeLLM

DIRECT = ("restarted", "api_first")
APPLICATION = ("two_clients", "trimmed", "both")
MALFORMED = ("surrogate", "nested")
_API = '{"event":"redis_unavailable","error_type":"ConnectionError"}'
_RETRY = '{"event":"redis_retry","error_type":"ConnectionError"}'


def cluster_for(case):
    if case == "restarted":
        return FakeCluster("redis_requirepass")
    if case == "api_first":
        cluster = FakeCluster("redis_runtime_auth")
        cluster._clients_lose_redis()
        return cluster
    if case in APPLICATION:
        cluster = FakeCluster("password")
        if case in ("two_clients", "both"):
            cluster.logs["api-6c9f-a"] = [_API]
        if case in ("trimmed", "both"):
            cluster.logs["worker-7d4b-a"].extend([_RETRY] * 16)
        return cluster
    if case not in MALFORMED:
        raise ValueError("unknown test fixture")
    cluster = FakeCluster("secret_rotated")
    extra = '"\\ud800"' if case == "surrogate" else "[" * 520 + "0" + "]" * 520
    cluster.logs["api-9b2c-c"] = [
        '{"event":"redis_unavailable","error_type":"AuthenticationError","x":' + extra + "}"
    ]
    return cluster


def read(case, exit_name):
    model = FakeLLM(script(exit_name, CLEAR))
    tools = tools_for(cluster_for(case))
    try:
        result = CodeSopAgent(model, review_redis_auth=True).diagnose("check", NS, tools)
    except (UnicodeEncodeError, RecursionError):
        if case not in MALFORMED:
            raise
        return {"cases": 1, "raised": 1}
    trace = [e for e in tools.trace.events if e["name"] == "redis_auth_review"]
    return {
        "cases": 1,
        "raised": 0,
        "held": int(result.diagnosis.status == "undetermined"),
        "cleared": int(result.diagnosis.status == "no_fault_found"),
        "reviewed": len(trace),
        "tools": tools.budget.tool_calls,
        "replies": tools.budget.model_calls,
    }


def collect():
    out = {}
    for case in (*DIRECT, *APPLICATION, *MALFORMED):
        stats = Counter()
        for route in EXITS if case in DIRECT else EXITS[1:]:
            stats.update(read(case, route))
        out[case] = stats
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
