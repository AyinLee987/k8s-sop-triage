"""A nonempty public assistant message is neither a diagnosis nor a repair."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_first_verified import _example
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import drift_statement_windows as audit


def _choices(h):
    return [m for m in h if m["role"] == "assistant"]


def _sequence():
    h = _raw(
        [query(ADDRESS)],
        [query(IP, err=BAD_IP), _time()],
        [query(ADDRESS)],
        [_time()],
        [query(ADDRESS)],
        [_time()],
    )["messages"]
    for t, m in enumerate(_choices(h)[:-1], 1):
        m["reasoning_content"] = "private do not copy"
        m["content"] = "public do not copy" if t in (1, 2, 5) else "  \t"
    return h


def test_none_of_same_turn_final_or_reasoning_fills_a_window():
    h = _example()["messages"]
    _choices(h)[0]["content"] = "reported already"
    assert audit.positions(h) == {
        "tool_turns": 1,
        "public_turns": [1],
        "batches": [{"turn": 1, "issued": [1, 2], "category": "next_is_answer", "public_turns": []}],
    }
    h[2:4] = reversed(h[2:4])
    assert audit.positions(h)["batches"][0]["issued"] == [1, 2]


def test_distinct_turns_are_counted_within_runs_and_keep_earliest_ties(monkeypatch):
    h = _sequence()
    before = deepcopy(h)
    monkeypatch.setattr(audit.redecision, "histories", lambda: [("one", h, []), ("two", h, [])])
    report = audit.collect()
    assert before == h
    result = report["records"]["one"]
    assert result["public_turns"] == [1, 2, 5]
    assert [(b["turn"], b["issued"], b["category"], b["public_turns"]) for b in result["batches"]] == [
        (2, [2, 3], "later_only", [5]),
        (4, [5], "immediate", [5]),
        (6, [7], "next_is_answer", []),
    ]
    assert report["counts"] == {
        "runs": 2,
        "tool_turns": 12,
        "public_turns": 6,
        "unique_turns_after_issue": 2,
        "shared_turns": 2,
    }
    assert report["all"] == {
        "batches": 6,
        "actions": 8,
        "tied_batches": 2,
        "silent": 0,
        "immediate": 2,
        "later_only": 2,
        "any_text": 4,
        "actions_with_opportunity": 6,
        "next_is_answer": 2,
    }
    assert report["first"]["later_only"] == 2 and report["first"]["actions"] == 4
    assert all(
        token not in json.dumps(report)
        for token in ("do not copy", "reasoning_content", "metadata", "root_causes", "jq_expr")
    )


def test_no_text_is_separate_from_no_more_tool_calls_and_from_no_issue():
    h = _sequence()
    _choices(h)[4]["content"] = None
    assert [b["category"] for b in audit.positions(h)["batches"]] == ["silent", "silent", "next_is_answer"]
    clean = _raw([query(ADDRESS)])["messages"]
    _choices(clean)[0]["content"] = "public"
    assert audit.positions(clean)["batches"] == []


@pytest.mark.parametrize("damage", ["missing", "wrong_id", "late", "nontext", "earlier_answer", "no_answer"])
def test_unusable_turns_are_not_silence(damage):
    h = _sequence()
    if damage == "missing":
        h.pop(2)
    elif damage == "wrong_id":
        next(m for m in h if m["role"] == "tool")["tool_call_id"] = "bad"
    elif damage == "late":
        i = next(i for i, m in enumerate(h) if m["role"] == "tool")
        h.insert(i + 1, h.pop(i))
    elif damage == "nontext":
        _choices(h)[2]["content"] = []
    elif damage == "earlier_answer":
        h.insert(1, deepcopy(h[-1]))
    else:
        h.pop()
    with pytest.raises((KeyError, ValueError)):
        audit.positions(h)
