"""Offline check of parent and free-investigation call limits. No real API or cluster."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster
from sop_redis_clear_replay import UNKNOWN, script
from sop_redis_event_replay import tools_for

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.llm import FakeLLM

# (tool calls and cache hits before the free loop), for four simulated cases.
STATES = {"secret_rotated": (8, 0), "redis_runtime_auth": (7, 2), "password": (10, 0), "redis_down": (5, 3)}
GROUPS = {
    "parent": ("model_one", "model_two", "tool", "duplicate"),
    "child": ("child_model", "child_tool"),
    "permitted": ("exact", "exact_duplicate", "immediate", "normal"),
}
EXPECTED = {
    "model_one": "max_model_calls",
    "model_two": "max_model_calls",
    "tool": "max_tool_calls",
    "duplicate": "no_progress_repeated_calls",
    "child_model": "max_model_calls",
    "child_tool": "max_tool_calls",
}


def run(state, case):
    n, duplicates = STATES[state]
    route = (
        "repeat" if case in ("duplicate", "exact_duplicate") else ("submit" if case == "immediate" else "error")
    )
    caps = {
        "model_one": {"max_model_calls": 1},
        "model_two": {"max_model_calls": 2},
        "tool": {"max_tool_calls": n},
        "duplicate": {"max_duplicate_calls": duplicates},
        "exact": {"max_tool_calls": n + 1, "max_model_calls": 3},
        "exact_duplicate": {"max_tool_calls": n, "max_model_calls": 3, "max_duplicate_calls": duplicates + 1},
        "immediate": {"max_tool_calls": n, "max_model_calls": 2},
    }.get(case, {})
    limits = {"child_model": {"free_model_calls": 1}, "child_tool": {"free_tool_calls": 0}}.get(case, {})
    tools = tools_for(FakeCluster(state))
    tools.budget = budget = Budget(**caps)
    model = FakeLLM(script(route, UNKNOWN))
    outcome = CodeSopAgent(model, **limits).diagnose("check", NS, tools)
    executed = [ev for ev in tools.trace.events if ev["type"] == "tool"]
    calls = sum(not ev.get("duplicate") for ev in executed)
    cache = len(executed) - calls
    if tools.budget is not budget or calls != budget.tool_calls or len(model.seen) != budget.model_calls:
        raise ValueError("inconsistent accounting")
    return {
        "cases": 1,
        "respected": int(outcome.stop_reason == EXPECTED.get(case, "submitted")),
        "submitted": int(outcome.stop_reason == "submitted"),
        "models": len(model.seen),
        "tools": calls,
        "duplicates": cache,
        "over_models": max(0, len(model.seen) - budget.max_model_calls),
        "over_tools": max(0, calls - budget.max_tool_calls),
        "over_duplicates": max(0, cache - budget.max_duplicate_calls),
        "reads": len(tools.runner.calls),
    }


def collect():
    result = {}
    for group, cases in GROUPS.items():
        stats = Counter()
        for state in STATES:
            for case in cases:
                stats.update(run(state, case))
        result[group] = stats
    return result


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
