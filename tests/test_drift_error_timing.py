"""An error can be available at a conflicting decision, even when unrelated."""

from copy import deepcopy

import pytest
from test_decision_drift import _requests
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix
from test_tool_followup_log import example

from scripts import decision_drift as cli
from scripts import drift_error_timing as timing
from triage import decision_drift


def _row(history, label="one"):
    report = decision_drift.locate(history, compacted=False)
    cli._check_steps(history, report)
    return {"run": label, **report}


def _batch():
    return _prefix([_bad()], [query(SECOND)])


def test_immediate_repeat_is_detectable():
    h = _batch()
    result = timing.summarize([_row(h)])
    assert result["totals"] == {"runs": 1, "decisions": 2, "errors": 1, "error_turns": 1}
    assert result["first_request_comparison"]["first_issue"] == {"issue_after_request": 1}
    for key in ("first_issue", "first_conflict", "any_issue", "conflicts", "conflicts_citing_errors"):
        assert result["on_new_error"][key] == {"turns": 1, "same_turn_as_new_error": 1}
    assert result["records"][0]["explicit_links"] == [
        {"source": 1, "visible_from": 2, "turn": 2, "issued": 2}
    ]


def test_mixed_draft_and_parallel_errors_count_once_each():
    h = _prefix([_bad(), _bad()], [query(SECOND)])
    new = _requests(("example", CONFLICT))
    new["tool_calls"][0]["function"]["arguments"] = '{"namespace":}'
    h[-1]["tool_calls"].insert(0, new["tool_calls"][0])
    s = timing.summarize([_row(h)])
    assert s["totals"]["errors"] == 2 and s["totals"]["error_turns"] == 1
    for row in s["on_new_error"].values():
        assert row == {"turns": 1, "same_turn_as_new_error": 1}
    assert [e["source"] for e in s["records"][0]["explicit_links"]] == [1, 2]


def test_unrelated_new_action_is_a_coincidence():
    h = _batch()
    h[-1] = _requests(("other", CONFLICT))
    s = timing.summarize([_row(h)])
    assert s["on_new_error"]["any_issue"]["same_turn_as_new_error"] == 1
    assert not s["records"][0]["explicit_links"]
    assert not s["on_new_error"]["conflicts_citing_errors"]["turns"]


def test_same_request_and_new_issue_in_a_different_investigation_do_not_overlap():
    first = _row(example()["messages"])
    h = _prefix([query(SECOND)], [query(SECOND)])
    h[-1] = _requests(("c", CONFLICT))
    other = _row(h, "two")
    assert first["first_error"][0]["visible_from"] == other["first_issue"][0]["turn"] == 2
    s = timing.summarize([first, other])
    assert s["first_request_comparison"]["first_issue"] == {"same_requests": 1, "issue_only": 1}
    assert s["on_new_error"]["any_issue"] == {"turns": 2, "same_turn_as_new_error": 0}
    with pytest.raises(ValueError):
        timing.summarize([first, deepcopy(first)])


def test_tied_requests_and_terminal_reports_are_not_arbitrarily_chosen():
    a, b, c = ({"turn": 2, "issued": n} for n in (1, 2, 3))
    assert timing._first([a, b], [b, a]) == "same_requests"
    assert timing._first([a, b], [a]) == "partial_overlap"
    assert timing._first([a, b], [c]) == "different_actions_same_turn"
    assert timing._first([a, b], [{"turn": 3, "issued": None}]) == "issue_after_request"
    assert timing._first([a], [{"turn": 1, "issued": 1}]) == "issue_before_request"
    assert timing._first([a], []) == "error_only"
    assert timing._first([], []) == "neither"
