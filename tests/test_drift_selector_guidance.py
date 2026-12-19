"""A bare field selector and valid filters that happen to have the same spelling."""

import json
from itertools import product

import pytest
from test_decision_selectors import _error
from test_drift_guidance import _get
from test_drift_verified_prompt import _boundaries, _tails
from test_table_columns import _PORT, _table
from test_table_literals import table
from test_tool_localization_query import _raw

from scripts import drift_guidance_replay as replay
from triage import decision_drift, drift_guidance, drift_repair, drift_revision


@pytest.mark.parametrize("field,label,pattern", list(product((None, "", "null"), repeat=3)))
def test_only_neighboring_literals_get_an_extra_caution(field, label, pattern):
    h = _raw([table(field=field, label=label, pattern=pattern)])["messages"]
    actor, rows, baseline = next(_boundaries(h))
    actual = _get(actor, rows)
    if field != "null" or "null" not in (label, pattern):
        assert actual == baseline
    else:
        [text] = _tails(rows, actual)
        assert drift_guidance._MARK in text
        assert ("带有 null 键" in text) == (label == "null")
        assert ("含小写 null" in text) == (pattern == "null")
        assert "单独移除" in text


@pytest.mark.parametrize("field", ["metadata.name=null", "metadata.name", "None", "NULL", "null "])
def test_similar_fields_do_not_trigger_literal_guidance(field):
    h = _raw([table(field=field, label="null", pattern="null", error=_error())])["messages"]
    actor, rows, baseline = next(_boundaries(h))
    assert _get(actor, rows) == baseline


@pytest.mark.parametrize("flip", [False, True])
def test_both_tied_actions_get_their_own_conditions_in_reverse_arrival_order(flip):
    calls = [
        table(field="null", label="null", pattern="null", error=_error(label="null")),
        table(field="null", pattern="null", error=_error()),
        table(field="metadata.name=null", label="null", pattern="private"),
    ]
    if flip:
        calls[0], calls[1] = calls[1], calls[0]
    h = _raw([table(), table(label="tier=null")], calls)["messages"]
    replies = {m["tool_call_id"]: m for m in h[6:9]}
    h[6:9] = [replies[c["id"]] for c in reversed(h[5]["tool_calls"])]
    steps = _boundaries(h)
    next(steps)
    actor, rows, baseline = next(steps)
    actual = _get(actor, rows, 1024)
    assert actual[6] == rows[6]
    a, b = _tails(rows, actual)
    assert "#4" in a and "#3" in b
    assert ("带有 null 键" in a) is flip and ("带有 null 键" in b) is not flip
    assert all("含小写 null" in t and "private" not in t and "boutique" not in t for t in (a, b))
    size = len((a + b).encode())
    assert _get(actor, rows, size - 1) == baseline
    assert _get(actor, rows, size) == actual
    expected = replay._expected(h, decision_drift.locate(h, compacted=False))
    assert set(expected[3]) == {3, 4}
    restored, found, _ = replay._strip(
        rows, actual, {c["id"]: n for n, c in enumerate(h[5]["tool_calls"], 3)}, expected[3]
    )
    assert restored == baseline and set(found) == {3, 4}


def test_other_column_failure_is_not_promoted_to_selector_only():
    h = _raw([_table("pods", _PORT, field="null", pattern="null")])["messages"]
    actor, rows, baseline = next(_boundaries(h))
    assert baseline and _get(actor, rows) == baseline


def test_only_the_field_failed_but_mass_clearing_would_change_two_other_conditions():
    draft = _raw([table(field="null", label="null", pattern="null")])["messages"][:3]
    inspection = drift_repair.inspect(draft, compacted=False)
    assert not inspection["previews"] and inspection["actions"][0]["check"] == "review"
    fn = draft[-1]["tool_calls"][0]["function"]
    for more in ([], ["label_selector", "filter_pattern"]):
        keys = ["field_selector", *more]
        params = {**json.loads(fn["arguments"]), **dict.fromkeys(keys)}
        review = drift_revision.compare(
            draft, compacted=False, issued=1, replacement={**fn, "arguments": json.dumps(params)}
        )
        assert review["before"] == ["invalid_field_selector"] and not review["after"]
        assert review["changes"] == [{"field": key, "change": "removed"} for key in keys]
