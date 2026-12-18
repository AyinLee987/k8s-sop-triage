"""Public words and a checkable version are separate signals."""

import json
from copy import deepcopy

import pytest
from test_catalog_answer import draft, live, route

from scripts import drift_public


def test_tool_rationale_before_the_source_and_a_statement_after_it_remain_distinct():
    rows = [*live(), route()]
    rows[0]["content"] = "private opening"
    rows[2]["content"] = "  \n"
    rows[2]["reasoning_content"] = "private thought"
    rows[4]["content"] = "private next task"
    original = deepcopy(rows)
    result = drift_public.positions(rows)
    assert rows == original and "private" not in json.dumps(result)
    assert result == {
        "submitted": 4,
        "public_tools": [1, 3],
        "source": [3, 4],
        "route": [4],
        "public_with_source": [3],
        "public_with_route": [],
        "terminal_check": "check_recommendation_product_route",
    }


def test_ignoring_the_next_action_content_cannot_change_evidence_availability():
    rows = [*live(), draft()]
    rows[-1]["token_count"] = 12
    baseline = drift_public.positions(rows)
    assert baseline["public_tools"] == []
    assert baseline["terminal_check"] == "check_recommendation_caller"
    for msg in rows:
        if msg["role"] == "assistant" and msg.get("tool_calls"):
            msg["reasoning_content"] = "an explicit but nonpublic hypothesis"
    assert drift_public.positions(rows) == baseline
    rows[1]["content"] = rows[1]["content"].replace("v0.10.3", "v1.2.3")
    after = drift_public.positions(rows)
    assert not after["source"] and not after["route"] and after["terminal_check"] is None


@pytest.mark.parametrize("damage", ["missing_reply", "missing_answer", "intermediate_answer", "nonstr"])
def test_uninterpretable_timeline_is_not_counted_as_silent(damage):
    rows = [*live(), draft()]
    if damage == "missing_reply":
        rows.pop(1)
    if damage == "missing_answer":
        rows.pop()
    if damage == "intermediate_answer":
        rows.insert(2, draft())
    if damage == "nonstr":
        rows[0]["content"] = []
    with pytest.raises((KeyError, ValueError)):
        drift_public.positions(rows)


def test_one_message_is_not_a_count_of_tools_or_an_additional_final_claim(monkeypatch):
    rows = [*live(), draft()]
    rows[4]["content"] = "private"
    monkeypatch.setattr(drift_public.redecision, "histories", lambda: [("sample", rows, [])])
    counts = drift_public.collect()["counts"]
    assert counts == {
        "runs": 1,
        "tools": 3,
        "with_text": 1,
        "source_runs": 1,
        "source_tools": 1,
        "source_tools_with_text": 1,
        "route_tools": 0,
        "route_tools_with_text": 0,
        "terminal_checks": 1,
    }
