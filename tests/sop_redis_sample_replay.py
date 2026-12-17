"""Measure the cost and misses of a single optional peer read after a submitted attribution."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_redis_clear_replay import WRONG, script
from sop_redis_event_replay import tools_for
from sop_redis_peer_replay import CONTROLS, NEW, OLD, PAIRS, SECOND, fixture

from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM


def trial(cluster, route, enabled, *, proposal=WRONG, max_tools=25):
    tools = tools_for(cluster)
    tools.budget.max_tool_calls = max_tools
    if route == "cached":
        seq = script("submit", proposal)
        seq.insert(1, ChatResult("", [{"id": "old", "name": "get_logs", "arguments": {"pod": SECOND}}]))
    else:
        seq = script(route, proposal)
    model = FakeLLM(seq)
    result = CodeSopAgent(model, review_redis_auth=True, read_redis_peer=enabled).diagnose("check", NS, tools)
    events = [e for e in tools.trace.events if e["name"] == "redis_peer_sample"]
    return result, model.seen, tools, events


def run(case, route, branch=True):
    cluster = fixture(case, branch)
    a, shown, base, _ = trial(cluster, route, False)
    b, seen, tools, events = trial(cluster, route, True)
    if shown != seen or a.stop_reason != b.stop_reason or base.budget.model_calls != tools.budget.model_calls:
        raise ValueError("changed requests, stop or scripted messages")
    calls = Counter(map(tuple, tools.runner.calls))
    first = Counter(map(tuple, base.runner.calls))
    extra = list((calls - first).elements())
    if (
        first - calls
        or len(extra) > 1
        or any(
            "logs" not in cmd or "--previous" in cmd or "--tail=60" not in cmd or not ({OLD, SECOND} & set(cmd))
            for cmd in extra
        )
    ):
        raise ValueError("unexpected additional action")
    d = b.diagnosis
    peer = SECOND if case == "second" else OLD
    return {
        "pairs": 1,
        "base_reads": len(base.runner.calls),
        "extra": len(extra),
        "base_tools": base.budget.tool_calls,
        "tools": tools.budget.tool_calls,
        "replies": tools.budget.model_calls,
        "base_hold": int(a.diagnosis.status == "undetermined"),
        "hold": int(d.status == "undetermined"),
        "secret": int((d.object or {}).get("kind") == "Secret"),
        "cited": int(all("Pod/" + n in str(d.evidence) for n in (peer, NEW))),
        "cached": sum(e["cached"] for e in events),
        "unavailable": sum(e["state"] == "unavailable" for e in events),
    }


def collect():
    totals = {}
    for group, cases, branch, routes in (
        ("one_read", PAIRS, True, ("direct", "submit")),
        ("controls", CONTROLS, True, ("direct", "submit")),
        ("cached", ("second",), True, ("cached",)),
        ("application", PAIRS, False, ("direct", "submit")),
    ):
        counters = Counter()
        for case in cases:
            for route in routes:
                counters.update(run(case, route, branch))
        totals[group] = counters
    return totals


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
