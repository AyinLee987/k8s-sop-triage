"""Compare pending unsigned edits without providing a follow-up reply."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from field_pattern_replay import trials
from field_selector_replay import _cases
from test_decision_correction import _walk
from test_endpoint_dispatch import FIRST, SECOND, _bad
from test_endpoint_query import query
from test_tool_localization_query import _raw

from triage import decision_review, dispatch_draft, dispatch_review


def cases():
    seen = set()
    for group, *rest in [c + (w,) for c in _cases() for w in (False, True)] + list(trials()):
        selector, condition, _, _, wrapped = rest
        key = selector, condition, wrapped
        if key in seen:
            continue
        seen.add(key)
        target = (
            "blocked"
            if group in ("contradiction", "impossible", "empty")
            else "unverified"
            if group == "unsupported"
            else "eligible"
        )
        yield target, *key


def prefix(selector, condition, wrapped):
    def call(expr):
        text = expr.replace(".items[] |", f".items[] | select({condition}) |")
        if wrapped:
            text = "[" + text + "]"
        req = _bad(text) if expr == FIRST else query(text)
        result = req["result"]
        body = json.loads(result["data"])
        result["params"]["label_selector"] = body["scope"]["label_selector"] = selector
        result["data"] = json.dumps(body)
        return req

    return _raw([call(FIRST)], [call(SECOND)])["messages"][:-2]


def observe(messages):
    before = deepcopy(messages)
    summary = decision_review.review(messages)
    assert summary["state"] == "tools"
    probe = dispatch_review.plan(messages, static_checks=True)
    plain = dispatch_review.plan(messages)
    assert len(probe.items) == len(plain.items) == 1
    private = dispatch_draft.prepare(messages, static_checks=True)
    actor, steps = _walk(messages, "fields")
    assert messages == before and not steps[0] and steps[1] == bool(actor.adopted)
    assert steps[1] == (private.state == "ready") == bool(probe.items[0].params) == bool(plain.items[0].params)
    if steps[1]:
        assert actor.adopted["receipt"] == "awaiting"
        return "adopted"
    assert actor.evidence is None and probe.items[0].summary["action"] == "verify"
    return probe.items[0].summary["reason"]


def run():
    counts = Counter()
    for target, *params in cases():
        counts[f"{target}_{observe(prefix(*params))}"] += 1
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
