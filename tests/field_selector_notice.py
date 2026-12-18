"""First-choice risk on unique address queries, independent of any subsequent reply."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import product
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from test_decision_correction import _walk
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import dispatch_comparison
from scripts import field_selector_dispatch as trial
from triage import decision_pair, decision_review


def record(name, conflict, kind, wrapped, index):
    mode = "conflict" if conflict else "two"
    spec = trial._fixed(name, mode, kind, wrapped, "first" if index else "retry", True)
    error = None if conflict or not index else trial.lab._DIAGNOSTIC
    rows = [] if conflict or index else [{"peers": [f"192.0.2.{i}"]} for i in (1, 2)]
    if wrapped and not error:
        rows = [[row] for row in rows] or [[], []]
    call = query(spec["jq_expr"], rows, err=error)
    result = call["result"]
    data = json.loads(result["data"])
    result["params"]["label_selector"] = data["scope"]["label_selector"] = spec["label_selector"]
    data["total_items_processed"] = 0 if error else 2
    result["data"] = json.dumps(data)
    return _raw([call])


def inspect(raw):
    messages = raw["messages"][:-2]
    before = deepcopy(messages)
    actor, actions = _walk(messages, "fields")
    note = decision_review.review(messages)
    assert messages == before and actions == [False] and actor.latest == note
    assert actor.adopted is None and note["state"] == "tools" and len(note["notices"]) <= 1
    return note["notices"][0]["reason"] if note["notices"] else "none"


def run():
    counts = Counter()
    seen = set()
    for name, conflict, kind, wrapped, index in product(
        trial._SERVICES, (True, False), trial._KINDS, (True, False), (True, False)
    ):
        raw = record(name, conflict, kind, wrapped, index)
        request = raw["messages"][-3]["tool_calls"][0]["function"]["arguments"]
        assert request not in seen
        seen.add(request)
        reason = inspect(raw)
        paired = decision_pair.inspect(raw["messages"][:-1])
        assert paired["state"] == "reviewed" and bool(paired["matches"]) == (index and not conflict)
        rows = dispatch_comparison.audit(raw, static_checks=True)["rows"]
        if reason != "none":
            assert rows[0]["static_reason"] == reason
        assert not any(row["preview"] for row in rows)
        label = "conflicting" if conflict else "index" if index else "aligned"
        counts[f"{label}_{reason}"] += 1
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
