"""A peer reviewing someone else's drafts is a separate control from an author replay."""

import json
from itertools import product
from pathlib import Path

from triage import decision_drift

_DIR = Path(__file__).parent / "fixtures"
# Batch number and position within batch. A two-column error is one action.
_KEY = {(2, 1): "exclude_filter", (2, 2): "columns", (3, 1): "end_time", (4, 2): "field_selector"}


def _load(name):
    return json.loads((_DIR / f"dispatch_blind_{name}.json").read_text(encoding="utf8"))


def _locate(batch):
    calls = [
        {"id": f"public-{n}", "function": {"name": name, "arguments": raw}}
        for n, (name, raw) in enumerate(batch, 1)
    ]
    current = decision_drift.pending([{"role": "assistant", "tool_calls": calls}], compacted=False)
    assert current and current["turn"] == 1
    assert not any(t in json.dumps(current) for t in ("boutique", "healthz", "metadata.", "public-"))
    fields = []
    for event in decision_drift.actions(current):
        kind = event["kind"]
        if kind == "invalid_arguments":
            assert event["problem"] == "unquoted"
            field = event["field"]
        elif kind == "literal_log_time":
            (field,) = event["fields"]
        elif kind == "invalid_column_path":
            assert [c["column"] for c in event["problems"]] == [2, 3]
            field = "columns"
        else:
            assert kind == "invalid_field_selector"
            field = "field_selector"
        fields.append((event["issued"], field))
    return fields


def test_independent_read_and_pre_dispatch_program_are_both_compared_to_the_key():
    batches = _load("cases")
    peer = _load("review")
    expected = sorted((b, n, f) for (b, n), f in _KEY.items())
    assert len(batches) == 4 and all(len(batch) == 2 for batch in batches)
    assert all(r["reason"].strip() for r in peer)
    assert sorted((r["batch"], r["request"], r["field"]) for r in peer) == expected
    assert [(b, n, f) for b, batch in enumerate(batches, 1) for n, f in _locate(batch)] == expected


def test_reordering_or_repeating_a_neighbor_never_moves_an_issue_onto_another_call():
    # These are cross-checks on the same eight drafts, not extra blind reviews.
    labeled = [
        (call, _KEY.get((b, n)))
        for b, batch in enumerate(_load("cases"), 1)
        for n, call in enumerate(batch, 1)
    ]
    assert len(labeled) == 8
    for pair in product(labeled, repeat=2):
        assert _locate([call for call, _ in pair]) == [(n, f) for n, (_, f) in enumerate(pair, 1) if f]
