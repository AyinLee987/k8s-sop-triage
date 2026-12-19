"""No history files. Compare the selected call, even when later receipts say nothing useful."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _origin
from test_log_arguments import FIXED, broken
from test_tool_followup_log import example
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import drift_proposal_matches as audit


def _log(*others):
    h = _raw([result(params=FIXED)], *others)["messages"]
    h[2]["tool_calls"][0]["function"]["arguments"] = broken()
    return h


def _read(h):
    before = deepcopy(h)
    r = audit.inspect(h, compacted=False)
    assert h == before and r is not None
    assert all(
        s not in json.dumps(r) for s in ("private", SECRET, "2025-", '"arguments":', "pod_name", "metadata.")
    )
    return r


def _fixed():
    return result(params=FIXED)


def test_original_request_erred_next_call_matches_even_if_no_data_is_shown():
    h = _log(
        [
            result(params={**FIXED, "pod_name": "other"}),
            result(params=dict(reversed(list(FIXED.items()))), status="no_data"),
        ]
    )
    original = _read(h[:3])
    assert original["rows"][0]["options"][0]["later"] == []
    assert audit.counts(original, first=True)["opportunity"] == 0
    # Both choices are already known before either of their replies.
    a = _read(h[:5])
    b = _read(h)
    assert a["rows"] == b["rows"]
    assert a["rows"][0]["options"] == [
        {"check": "quotes", "prior": [], "parallel": [], "later": [{"issued": 3, "turn": 2}]}
    ]
    counts = audit.counts(b, first=True)
    assert counts["next_exclusive_sources"] == counts["matched_sources"] == 1 and not counts["raw_resend"]


@pytest.mark.parametrize(
    "change", [{"pod_name": "other"}, {"limit": True}, {"limit": 4}, {"filter": "different"}]
)
def test_same_tool_and_later_not_first_opportunity(change):
    h = _log([result(params={**FIXED, **change})], [_fixed()], [_fixed()])
    r = _read(h)
    count = audit.counts(r, first=True)
    assert count["same_tool"] == count["exclusive_sources"] == 1
    assert count["distinct_requests"] == 2 and count["next_exclusive_sources"] == 0


@pytest.mark.parametrize(
    "damage", ["array", "number", "bool", "empty", "null", "expr", "tool", "invalid", "duplicate"]
)
def test_strict_comparison_is_not_a_default_or_semantic_comparison(damage):
    fn = {"name": "query", "arguments": '{"x":1,"expr":" .a","a":[1,2]}'}
    assert audit._same(fn, dict(fn, arguments='  { "a": [1,2], "x": 1, "expr":" .a" }'))
    if damage == "tool":
        assert not audit._same(fn, dict(fn, name="other"))
        return
    if damage == "invalid":
        bad = dict(fn, arguments="{")
        assert not audit._same(bad, bad)
        return
    replacement = {
        "array": ("[1,2]", "[2,1]"),
        "number": (":1,", ":1.0,"),
        "bool": (":1,", ":true,"),
        "empty": ("}", ',"opt":""}'),
        "null": ("}", ',"opt":null}'),
        "expr": (" .a", ".a"),
        "duplicate": ("}", ',"x":1}'),
    }
    assert not audit._same(fn, dict(fn, arguments=fn["arguments"].replace(*replacement[damage])))


def test_identical_invalid_args_are_only_a_raw_resend():
    h = _log([_fixed()])
    h[4]["tool_calls"][0]["function"]["arguments"] = broken()
    r = _read(h)
    assert r["rows"][0]["raw_resend"]
    assert audit.counts(r, first=True)["matched_sources"] == 0


def test_new_proposal_cannot_be_generated_from_a_preexisting_equivalent_call():
    h = _raw([_fixed(), _fixed()])["messages"]
    h[2]["tool_calls"][0]["function"]["arguments"] = broken()
    r = _read(h)
    assert r["rows"][0]["options"] == []


def test_two_options_for_one_source_keep_filter_gates_and_no_double_credit():
    for pattern, expected in [
        (None, ["confirm_revision_query", "confirm_revision_table"]),
        ("private", ["review_row_filter"]),
    ]:
        h = _raw([_origin(pattern=pattern)], [_origin()])["messages"]
        _, candidates = audit._available(h[:3])
        assert list(candidates[1]) == expected
        h[4]["tool_calls"][0]["function"] = candidates[1][expected[-1]]
        r = _read(h)
        counts = audit.counts(r, first=True)
        assert counts["options"] == len(expected)
        assert counts["with_proposal"] == counts["matched_sources"] == counts["next_exclusive_sources"] == 1


def test_preexisting_parallel_and_shared_future_hits_are_not_unique_sources():
    fn = {"name": "a", "arguments": "{}"}
    original = dict(fn, arguments='{"before":1}')
    calls = {1: (1, fn), 2: (2, original), 3: (2, fn), 4: (2, original), 5: (3, fn)}
    rows = [audit._observe({"turn": 2, "issued": k, "first": True}, calls, {"check": fn}) for k in (2, 4)]
    assert rows[0]["options"] == [
        {"check": "check", "prior": [1], "parallel": [3], "later": [{"turn": 3, "issued": 5}]}
    ]
    counts = audit.counts({"first": 2, "rows": rows}, first=True)
    assert counts["matched_sources"] == 2 and counts["exclusive_sources"] == 0
    assert counts["distinct_requests"] == counts["multi_source_requests"] == 1


def test_invalid_input_or_missing_prior_receipt_cannot_back_a_match():
    h = _log([_fixed()])
    assert audit.inspect(h, compacted=True) is None
    assert audit.inspect(h[:3] + h[4:], compacted=False) is None
    h[3]["tool_call_id"] = "other"
    assert audit.inspect(h, compacted=False) is None


def test_an_actual_page_becomes_visible_later_than_a_matching_request():
    h = example({})["messages"]
    hit = _read(h[:3])["rows"][0]["options"][0]["later"][0]
    assert hit == {"issued": 2, "turn": 2}
    hit = _read(h)["rows"][0]["options"][0]["later"][0]
    assert hit["log_page"] == {"visible_from": 3, "shown": 1, "available": 1}
    h[3]["content"] = "unverified text"
    assert "log_page" not in _read(h)["rows"][0]["options"][0]["later"][0]
