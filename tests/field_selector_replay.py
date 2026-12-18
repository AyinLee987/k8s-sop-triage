"""Scripted, unsigned address correction with a second equivalent read."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_decision_correction import _walk
from test_endpoint_dispatch import CORRECT, FIRST, SECOND, _bad
from test_endpoint_query import query
from test_tool_localization_query import _raw

from triage import decision_correction, field_recheck

_KEY = "kubernetes.io/service-name"
_A = f'.metadata.labels["{_KEY}"]=="paymentservice"'
_B = f'.metadata.labels["{_KEY}"]=="shippingservice"'
_ZONE = '.metadata.labels["zone"]=="west"'
_SEL = _KEY + "=paymentservice"


def _cases():
    for op in ("=", "==", " = "):
        selector = _KEY + op + "paymentservice"
        yield "contradiction", selector, _B, 1, 1
        yield "contradiction", selector, _B + " or " + _ZONE.replace("zone", _KEY), 1, 2
        yield "missing", selector, _A, 1, 2
        yield "missing", selector, _B + " or " + _A, 1, 2
        yield "compatible", selector, _A, 2, 2
        yield "compatible", selector, _B + " or " + _ZONE, 1, 2
    yield "contradiction", _KEY + "!=shippingservice", _B, 1, 1
    yield "contradiction", "!" + _KEY, _B, 1, 1
    yield "contradiction", _SEL + ",zone=east", _B + " or " + _ZONE, 1, 2
    yield "contradiction", _SEL + "," + _KEY + "=shippingservice", _ZONE, 1, 1
    yield "missing", _SEL + ",region in (foo,bar)", _A + " or " + _ZONE, 1, 2
    yield "compatible", "region in (foo,zone,west)", _ZONE, 1, 2
    yield "compatible", _KEY + "!=shippingservice", _A, 1, 2
    yield "compatible", "zone=east", _B, 1, 2
    yield "compatible", _SEL, _B + ' or .metadata.name=="another"', 1, 2
    yield "compatible", None, _B, 1, 2


def _trial(selector, predicate, count, total, wrapped):
    rows = [{"peers": [f"192.0.2.{i + 1}"]} for i in range(count)]

    def call(expr):
        text = expr.replace(".items[] |", f".items[] | select({predicate}) |")
        if wrapped:
            text = "[" + text + "]"
        rec = _bad(text) if expr == FIRST else query(text, [rows] if wrapped else rows)
        res = rec["result"]
        data = json.loads(res["data"])
        res["params"]["label_selector"] = data["scope"]["label_selector"] = selector
        if expr != FIRST:
            data["total_items_processed"] = total
        res["data"] = json.dumps(data)
        return rec

    original = _raw([call(FIRST)], [call(SECOND)])["messages"]
    after = _raw([call(FIRST)], [call(CORRECT)], [call(CORRECT)])["messages"]
    # Always exercise the two receipt readers on an already issued sequence.
    # Some of these edits can now be rejected *before* the second request.
    source = {"issued": 2, "turn": 2, "kind": "address_field"}
    status, evidence = decision_correction._receipt(after[:-3], source)
    note = field_recheck.review(after, source=2, kind="address_field")
    (last,) = note["last"]
    assert status == last["state"] == "nonempty" and last["issued"] == 3 and last["evidence"] == evidence
    actor, actions = _walk(original[:-2], "fields")
    if actions[-1]:
        actor, actions = _walk([*original[:-2], *after[len(original) - 2 :]], "fields")
        assert actions == [False, True, False, False] and actor.adopted["receipt"] == "nonempty"
        assert actor.evidence == evidence and actor.latest["recheck"] == note
    else:
        assert actions == [False, False] and actor.adopted is None
        assert actor.latest["notices"][0]["reason"] in ("selector_conflict", "selector_unverified")
    return evidence["state"]


def run():
    counts = Counter()
    for kind, selector, predicate, count, total in _cases():
        for wrapped in (True, False):
            state = _trial(selector, predicate, count, total, wrapped)
            counts[f"{kind}_{state}"] += 1
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
