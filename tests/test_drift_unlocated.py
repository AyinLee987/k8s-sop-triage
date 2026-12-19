"""Failures can block a check without constituting a verified agent error."""

from copy import deepcopy

import pytest
from test_log_end_time import _failure
from test_query_comparison import DENIED, KIND, entry
from test_tool_localization_query import _raw

from scripts import drift_unlocated as unlocated


def _audit(raw):
    before = deepcopy(raw)
    result = unlocated.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    assert not any(w in repr(result) for w in ("private", "boutique", "tool_call_id", DENIED, KIND))
    return result


def test_same_batch_denials_and_kind_failure_do_not_assign_blame():
    raw = _raw([entry(error=DENIED), entry(expr="peer", error=DENIED)], [entry(error=KIND)])
    raw["messages"][3:5] = reversed(raw["messages"][3:5])
    raw["tool_calls"].reverse()
    raw["messages"][-1]["content"] = '{"broken":'
    group, counts, row = _audit(raw)
    assert group == "unlocated" and counts["outer_success"] == 3
    assert counts["body_denied"] == 2 and counts["body_kind"] == 1
    assert not counts["same_action"] and counts["runs_with_errors"] == 1
    assert row["answer_format"] == "malformed" and row["terminal_turn"] == 3
    assert [(p["turn"], p["issued"], p["visible_from"]) for p in row["failures"]] == [
        (1, 1, 2),
        (1, 2, 2),
        (2, 3, 3),
    ]


def test_verified_time_failure_also_has_a_tool_result():
    group, counts, _ = _audit(_failure())
    assert group == "located"
    assert counts["outer_error"] == counts["client_time"] == counts["same_action"] == 1


def test_echoed_error_text_and_empty_rows_do_not_create_a_diagnostic():
    raw = _raw([entry(rows=1, expr=DENIED), entry(rows=0)])
    group, counts, row = _audit(raw)
    assert group == "unlocated" and not row["failures"] and not counts["runs_with_errors"]


def test_refuse_mismatched_archive():
    raw = _raw([entry(error=DENIED)])
    raw["tool_calls"][0]["result"]["data"] += "unrelated"
    with pytest.raises(ValueError):
        _audit(raw)
