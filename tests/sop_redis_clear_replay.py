"""Matched Redis authentication contradictions, including the free-investigation exit."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster
from sop_redis_event_replay import tools_for

from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM

JUDGMENTS = ("secret_rotated", "api_password_notready", "redis_runtime_auth", "password")
EXITS = ("direct", "submit", "repeat", "error", "unrelated", "plain", "together")
CLEAR = {"status": "no_fault_found", "cause_category": "no_fault", "cause": "clean"}
UNKNOWN = {"status": "undetermined", "cause_category": "other", "unknowns": ["more evidence"]}
WRONG = {
    "status": "root_cause_found",
    "cause_category": "dependency_auth_failed",
    "object": {"kind": "Secret", "name": "redis-auth"},
    "cause": "unsupported original claim",
}


def _call(name, **kwargs):
    return {"id": "fake_" + name, "name": name, "arguments": kwargs}


def script(route, answer):
    final = ChatResult(json.dumps(answer))
    if route == "direct":
        return [final]
    first = ChatResult(json.dumps(UNKNOWN))
    submit = _call("submit_diagnosis", **answer)
    if route == "plain":
        return [first, final, final]
    if route == "together":
        # The loop prioritizes submission so the other requested call isn't executed.
        return [first, ChatResult("", [_call("get_logs", pod="other"), submit])]
    extra = {
        "submit": [],
        "repeat": [_call("overview")],
        "error": [_call("get_logs", pod="missing")],
        "unrelated": [_call("get_logs", pod="api-6c9f-a", tail=1)],
    }[route]
    return [first, *([ChatResult("", extra)] if extra else []), ChatResult("", [submit])]


def trial(state, route, answer, enabled):
    model = FakeLLM(script(route, answer))
    tools = tools_for(FakeCluster(state))
    agent = CodeSopAgent(model, review_redis_auth=enabled)
    result = agent.diagnose("check", NS, tools)
    calls = sorted(
        json.dumps(e["args"], sort_keys=True) + e["name"] for e in tools.trace.events if e["type"] == "tool"
    )
    if len(model.seen) != tools.budget.model_calls or model.script:
        raise ValueError("unexpected reply count")
    return result, model.seen, calls, tools.budget


def collect():
    groups = {}
    for name, routes, answer in (
        ("direct", ("direct",), CLEAR),
        ("free", EXITS[1:], CLEAR),
        ("unresolved", EXITS[1:], UNKNOWN),
        ("unsupported_root", EXITS, WRONG),
    ):
        stats = Counter()
        for state in JUDGMENTS:
            for route in routes:
                a, prompts, calls, base = trial(state, route, answer, False)
                b, seen, reads, other = trial(state, route, answer, True)
                if prompts != seen or calls != reads or a.stop_reason != b.stop_reason:
                    raise ValueError("different inputs or exit")
                costs = ("model_calls", "tool_calls", "duplicate_calls")
                if any(getattr(base, k) != getattr(other, k) for k in costs):
                    raise ValueError("unmatched costs")
                stats.update({k: getattr(base, k) for k in costs})
                stats.update(
                    pairs=1,
                    changed=int(a.diagnosis != b.diagnosis),
                    clear_before=int(a.diagnosis.status == "no_fault_found"),
                    clear_after=int(b.diagnosis.status == "no_fault_found"),
                    unresolved_after=int(b.diagnosis.status == "undetermined"),
                    root_after=int(b.diagnosis.status == "root_cause_found"),
                )
        groups[name] = stats
    return groups


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
