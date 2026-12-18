"""Synthetic permission gaps, timing and controls. No credentials or cluster required."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import DENIED, entry
from test_tool_localization_query import _raw

from scripts import drift_denied


def _inspect(raw):
    before = deepcopy(raw)
    data = drift_denied.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    assert not any(
        word in json.dumps(data)
        for word in ("Forbidden", "SENSITIVE", "boutique", "original", "pods", "NEVER_EXPORT")
    )
    return data["denials"]


def test_parallel_denials_are_not_followups_and_numbers_are_not_archive_positions(monkeypatch):
    raw = _raw(
        [entry(error=DENIED), entry(error=DENIED)], [entry(expr="revised", error=DENIED), entry(rows=1)]
    )
    raw["tool_calls"][:2] = reversed(raw["tool_calls"][:2])
    first, second, last = _inspect(raw)
    assert [r["archive"] for r in (first, second, last)] == [2, 1, 3]
    assert first["verified"] and first["parallel"] == 1 and first["later"] == 2
    assert (
        first["next_batch"]
        == second["next_batch"]
        == [
            {"archive": 3, "issued": 3, "turn": 2, "changed_expression": True, "after": "denied"},
            {"archive": 4, "issued": 4, "turn": 2, "changed_expression": False, "after": "nonempty"},
        ]
    )
    assert not last["next_batch"]
    monkeypatch.setattr(
        drift_denied.redecision, "histories", lambda: [("sample", raw["messages"], raw["tool_calls"])]
    )
    assert drift_denied.collect()["later_exact_requests"] == 2


@pytest.mark.parametrize(
    "change",
    [{"kind": "services"}, {"label_selector": ""}, {"field_selector": "other"}, {"namespace": "other"}],
)
def test_scope_changes_are_separate_even_if_response_cannot_be_verified(change):
    (row,) = _inspect(_raw([entry(error=DENIED)], [entry(expr="new", change=change)]))
    assert row["later"] == 1 and not row["next_batch"]
    assert row["same_kind"] == int("kind" not in change)


def test_only_first_comparable_batch_and_no_outcome_based_selection():
    raw = _raw([entry(error=DENIED)], [entry(rows=1)], [entry(expr="later", error=DENIED)])
    first, last = _inspect(raw)
    assert first["next_batch"] == [
        {"archive": 2, "issued": 2, "turn": 2, "changed_expression": False, "after": "nonempty"}
    ]
    assert not last["next_batch"]
    raw["tool_calls"][1]["result"]["data"] = "{}"
    first, last = _inspect(raw)
    assert first["next_batch"] == [
        {"archive": 2, "issued": 2, "turn": 2, "changed_expression": False, "after": "unknown"}
    ]


@pytest.mark.parametrize("problem", ["wrong_receipt", "conflict", "success_rows", "echoed_error"])
def test_unverified_or_mixed_diagnostics_do_not_start_a_comparison(problem):
    raw = _raw([entry(error=DENIED, rows=int(problem == "success_rows"))], [entry()])
    if problem == "wrong_receipt":
        raw["tool_calls"][0]["result"]["data"] = "{}"
    elif problem == "conflict":
        next(m for m in raw["messages"] if m["role"] == "tool")["data"] = "extra"
    elif problem == "echoed_error":
        raw = _raw([entry(expr=DENIED)], [entry()])
    assert not _inspect(raw)


def test_missing_kind_keeps_unknown_count():
    raw = _raw([entry(error=DENIED)], [entry()])
    second = [m for m in raw["messages"] if m.get("tool_calls")][1]
    second["tool_calls"][0]["function"]["arguments"] = "{}"
    (row,) = _inspect(raw)
    assert row["unknown_kind"] == 1 and row["later"] == 1 and not row["next_batch"]
