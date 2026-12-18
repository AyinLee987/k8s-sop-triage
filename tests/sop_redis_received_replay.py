"""Counterbalance the identity and arrival order of two already-read API log pages."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS
from sop_redis_clear_replay import WRONG, script
from sop_redis_event_replay import tools_for
from sop_redis_peer_replay import CONTROLS, NEW, OLD, PAIRS, SECOND, fixture

from triage.agents import CodeSopAgent
from triage.llm import ChatResult, FakeLLM

_TIMINGS = tuple(case for case in PAIRS if case != "second")
_ORDERS = ((OLD, SECOND), (SECOND, OLD))


def request(pod, index, **kwargs):
    return {"id": f"log-{index}", "name": "get_logs", "arguments": {"pod": pod, **kwargs}}


def exercise(cluster, batches, *, review=True, extra=False, duplicates=3, answer=WRONG, tools=None):
    tools = tools if tools is not None else tools_for(cluster)
    tools.budget.max_duplicate_calls = duplicates
    seq = script("submit", answer)
    seq[1:1] = [ChatResult("", batch) for batch in batches]
    model = FakeLLM(seq)
    result = CodeSopAgent(model, review_redis_auth=review, read_redis_peer=extra).diagnose("check", NS, tools)
    return result, model, tools


def sample(case, witness, order):
    cluster = fixture(case, True)
    if witness == SECOND:
        cluster.logs[OLD], cluster.logs[SECOND] = cluster.logs[SECOND], cluster.logs[OLD]
    batch = [request(name, i) for i, name in enumerate(order)]
    before = None
    out = {}
    for mode in ("off", "review", "read"):
        result, model, tools = exercise(cluster, [batch], review=mode != "off", extra=mode == "read")
        budget = tools.budget
        calls = sorted(map(tuple, tools.runner.calls))
        if model.script or result.stop_reason != "submitted":
            raise ValueError("did not complete the same script")
        identity = (calls, model.seen, budget.tool_calls, budget.model_calls)
        if before is None:
            before = identity
        if identity != before:
            raise ValueError("changed free-investigation inputs, model or cluster reads")
        for name in order:
            if sum(name in call and "logs" in call and "--tail=60" in call for call in calls) != 1:
                raise ValueError("unpaired log response")
        d = result.diagnosis
        hold = d.status == "undetermined"
        cited = all(any(line.startswith("Pod/" + name + " ") for line in d.evidence) for name in (NEW, witness))
        if hold != cited or (not hold and (d.object or {}).get("kind") != "Secret"):
            raise ValueError("wrong or unsupported peer diagnosis")
        out[mode] = Counter(
            runs=1,
            replies=budget.model_calls,
            tools=budget.tool_calls,
            reads=len(calls),
            duplicates=budget.duplicate_calls,
            held=int(hold),
            cited=int(cited),
        )
    return out


def collect():
    out = {}
    for name, cases, witness in (
        ("first", _TIMINGS, OLD),
        ("second", _TIMINGS, SECOND),
        ("control", CONTROLS, OLD),
    ):
        groups = {mode: Counter() for mode in ("off", "review", "read")}
        for case, order in product(cases, _ORDERS):
            for mode, row in sample(case, witness, order).items():
                groups[mode].update(row)
        out[name] = groups
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
