"""Challenge the issue-time boundary, independent of the historical learning cohort."""

import json
from copy import deepcopy

import pytest
from test_decision_scope import _scenario
from test_decision_series import EXACT, _pending, root
from test_endpoint_dispatch import SECOND, _bad, _filtered
from test_endpoint_query import ADDRESS, BAD_IP, OK, query
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix, _reduced, _service
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from triage import decision_drift as drift


def _requests(*pairs):
    return {
        "role": "assistant",
        "tool_calls": [
            {
                "id": cid,
                "type": "function",
                "function": {"name": "fetch_pod_logs", "arguments": json.dumps(params)},
            }
            for cid, params in pairs
        ],
    }


def _check(messages):
    copy = deepcopy(messages)
    info = drift.locate(messages, compacted=False)
    assert info is not None
    all_steps = [
        drift.pending(messages[: i + 1], compacted=False)
        for i, m in enumerate(messages)
        if m["role"] == "assistant"
    ]
    assert all(all_steps)
    assert info["events"] == [e for step in all_steps for e in step["events"]]
    assert info["first"] == next((s["events"] for s in all_steps if s["events"]), [])
    assert copy == messages
    public = json.dumps(info)
    for private in ("private", "tool_call", "jq_expr", "visa_electron", "frontend-", "boutique"):
        assert private not in public
    return info


def test_repeated_address_access_is_the_decision_not_the_first_error():
    view = _check(_prefix([_bad()], [query(SECOND)]))
    assert view["first_error"] == [{"turn": 1, "visible_from": 2, "issued": 1, "kind": "jq_index"}]
    assert view["first"] == [{"turn": 2, "issued": 2, "prior": [1], "kind": "repeated_address_access"}]
    assert view["first_preview"]["issued"] == 2


def test_same_bad_expression_has_no_edit_preview_but_can_repeat_a_demonstrated_error():
    rows = _prefix([_bad()], [_bad()])
    info = _check(rows)
    assert info["first_preview"] is None
    assert info["first"][0]["prior"] == [1]
    assert drift.locate(tuple(rows), compacted=False) == info
    rows[2]["tool_calls"][0]["index"] = 8
    assert drift.pending(rows, compacted=False) is drift.locate(rows, compacted=False) is None


def test_simultaneous_calls_and_a_changed_scope_are_not_a_repeat():
    batch = [_bad(), _bad(SECOND)]
    assert not _check(_prefix(batch))["first"]
    h = _prefix([_bad()], [query(_filtered(SECOND, "other"))])
    assert not _check(h)["first"]


def test_only_removing_columns_is_a_gap_even_if_a_preview_is_possible():
    view = _check(_prefix([_service()], [_reduced()]))
    assert not view["events"]
    assert view["gaps"] == [{"turn": 2, "issued": 2, "prior": [1], "kind": "check_fields"}]


def test_a_corrected_log_request_is_not_a_reason_to_interrupt():
    info = _check(example()["messages"])
    assert not info["events"]
    (error,) = info["first_error"]
    assert error["issued"] == 1
    assert error["followup"] == {
        "issued": [2],
        "pages": [{"issued": 2, "shown": 1, "available": 1, "multiple_containers": False}],
        "visible_from": 3,
        "state": "full",
        "fields": ["logs"],
        "missing": [],
    }


def test_recovery_after_a_repeat_does_not_rewrite_what_was_known():
    rows = _raw([_bad()], [query(SECOND, err=BAD_IP)], [query(ADDRESS, OK)])["messages"]
    info = _check(rows)
    assert [e["issued"] for e in info["events"]] == [2]
    assert [e["followup"]["issued"] for e in info["errors"]] == [[3], [3]]
    assert not drift.locate(rows[:-2], compacted=False)["errors"][-1].get("followup")


def test_after_recovery_a_fresh_failure_is_not_resolved_by_an_old_page():
    rows = _raw([_bad()], [query(ADDRESS, OK)], [query(SECOND, err=BAD_IP)])["messages"]
    first, last = _check(rows)["errors"]
    assert first["followup"]["issued"] == [2] and "followup" not in last


def test_two_conflicts_in_one_batch_are_both_first_even_if_an_unrelated_call_is_between_them():
    other = {**CONFLICT, "exclude_filter": "different-text"}
    h = [_requests(("first", CONFLICT), ("second", other), ("third", CONFLICT))]
    info = _check(h)
    assert not info["first_error"]
    assert [e["issued"] for e in info["first"]] == [1, 3]
    assert {e["kind"] for e in info["events"]} == {"empty_by_construction"}
    assert not _check([_requests(("first", other))])["events"]


def test_median_contradiction_belongs_to_the_draft_even_if_a_query_failed_earlier():
    rows = example()["messages"][:-1] + [_pending(root(explains=EXACT))]
    report = _check(rows)
    (event,) = report["first"]
    assert event["kind"] == "median_conflict" and event["turn"] == 3
    assert event["issued"] is None and event["median_ms"] == 173 and event["reported_ms"] == 157
    assert report["errors"][0]["followup"]["visible_from"] == 3


@pytest.mark.parametrize("card", [False, True])
def test_report_issue_is_not_backdated_to_the_source_log(card):
    history, answer = _scenario(card)
    h = history + [{"role": "assistant", "content": json.dumps(answer)}]
    (e,) = _check(h)["first"]
    assert e["turn"] == 2 and e["prior"] == [1] and e["issued"] is None
    assert e["field"] == "root_causes.1.explains" and e["kind"] == "scope_conflict"
    assert not _check(h[:-2])["first"]
    answer["root_causes"][1]["role"] = "primary"
    h[-1]["content"] = json.dumps(answer)
    assert not _check(h)["first"]


@pytest.mark.parametrize("check", [drift.locate, drift.pending])
def test_refuse_missing_or_misaligned_history(check):
    rows = _prefix([_bad()], [query(SECOND)])
    assert check(rows, compacted=True) is None
    for bad in (
        [],
        None,
        rows[:-1],
        [*rows[:-2], rows[-1]],
        [*rows[:-1], {"role": "user", "content": "new"}, rows[-1]],
        [*rows[:-1], {"role": "assistant", "content": "finished"}, rows[-1]],
        [*rows[:-2], {**rows[-2], "tool_call_id": "wrong"}, rows[-1]],
    ):
        assert check(bad, compacted=False) is None
