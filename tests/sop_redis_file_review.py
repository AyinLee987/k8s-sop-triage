"""Submit a fixed runtime attribution and exact probe quote at two SOP exits."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_redis_clear_replay import script
from sop_redis_current_replay import COMPETING, OLD, WARNING
from sop_redis_current_replay import fixture as process
from sop_redis_event_replay import tools_for
from sop_redis_file_replay import FILES, GOOD, WIRING, fixture

from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM

PROPOSAL = {
    "status": "root_cause_found",
    "object": {"kind": "StatefulSet", "name": "redis"},
    "cause_category": "dependency_config_error",
    "cause": "Redis 的密码在运行时被改过",
    "evidence": [WARNING, "redis-config 与基线一致"],
}


def observe(c, route, enabled, proposal=PROPOSAL, extra=None):
    seq = script(route, proposal)
    if extra:
        seq.insert(1, ChatResult("", [{"id": "fresh", **extra}]))
    tools = tools_for(c)
    model = FakeLLM(seq)
    result = CodeSopAgent(model, review_redis_auth=enabled).diagnose("check", NS, tools)
    return result, model.seen, sorted(tools.runner.calls), tools.budget.tool_calls, tools.budget.model_calls


def trial(c, route):
    a = observe(c, route, False)
    b = observe(c, route, True)
    if a[1:] != b[1:] or a[0].stop_reason != b[0].stop_reason:
        raise ValueError("changed collection")
    d = b[0].diagnosis
    return {
        "pairs": 1,
        "tools": b[3],
        "replies": b[4],
        "base": int(a[0].diagnosis.cause == PROPOSAL["cause"]),
        "unchanged": int(d == a[0].diagnosis),
        "held": int(d.status == "undetermined" and bool(d.unknowns)),
        "file": int("requirepass" in d.cause and "include" in d.cause),
        "runtime": int(d.cause == PROPOSAL["cause"]),
    }


def collect():
    out = {}
    for group, modes in (
        ("no_basis", (*FILES, *WIRING)),
        ("override", ("after",)),
        ("present", GOOD),
        ("no_current", (*OLD, *COMPETING)),
    ):
        stats = Counter()
        for mode in modes:
            variants = (
                [process(mode)] if group == "no_current" else [fixture(mode, api) for api in (False, True)]
            )
            for c in variants:
                for route in ("direct", "submit"):
                    stats.update(trial(c, route))
        out[group] = stats
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
