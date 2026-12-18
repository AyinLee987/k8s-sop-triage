"""Synthetic prefix controls for empty-by-construction log queries and their later reads."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import INCLUDE, POD, page
from test_log_selection_observer import _history
from test_log_stages import page as empty

from scripts import decision_drift as cli
from triage import decision_drift


def _origin(matched=2, excluded=None, **changes):
    params = {"filter": INCLUDE, "exclude_filter": "PATTERN", "pod_name": POD, **changes}
    return "no_data", empty(5, matched, matched if excluded is None else excluded, **params)


def _later(content=INCLUDE, *, multi=False, other=False, **changes):
    args, body = page(**{"include": None, "exclude": None, "limit": 1, "available": 3, **changes})
    body = content + "\n" + body.partition("\n")[2]
    if multi:
        body = body.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    if other:
        args["pod_name"] = "frontend-other"
        body = body.replace(POD, args["pod_name"])
    return "success", (args, body)


def _messages(*pages, batch=1):
    return [*_history(*pages, batch=batch), {"role": "assistant", "content": "done"}]


def _checks(messages):
    before = deepcopy(messages)
    report = decision_drift.locate(messages, compacted=False)
    assert report is not None and messages == before
    cli._check_steps(messages, report)
    checks = report.get("filter_checks", [])
    public = json.dumps(checks) + "".join(cli._filter_note(c) for c in checks)
    for word in ("private", "PATTERN", POD, "boutique", "frontend-", "-60", "tool_call_id", "2026-"):
        assert word not in public
    return checks


def test_attempt_and_receipt_cannot_be_backdated_or_confused_with_evidence_of_a_match():
    msgs = _messages(_origin(0), _later("unrelated"), _later(INCLUDE.upper()))
    assert not _checks(msgs[:1])
    (opened,) = _checks(msgs[:3])
    assert opened["first_query"] == [2] and opened["first_rows"] == []
    assert "page" not in opened["later"][0]
    (seen,) = _checks(msgs[:5])
    assert seen["first_rows"] == [2] and not seen["first_match"]
    (done,) = _checks(msgs)
    assert done["first_match"] == [3]
    assert done["matched"] == done["excluded"] == 0
    assert done["later"][0]["window"] == "rolling"
    note = cli._filter_note(done)
    assert "仍然查空" in note and "第 4 轮 #3 显示 1/3 行" in note


def test_parallel_pages_are_tied_and_original_hits_are_computed_on_body_alone():
    rows = _messages(
        _origin(),
        _later(INCLUDE + ": other", multi=True),
        _later("server: " + INCLUDE, multi=True),
        _later(),
        batch=3,
    )
    (item,) = _checks(rows)
    assert item["first_rows"] == item["first_query"] == [2, 3, 4]
    assert item["first_match"] == [3, 4]
    assert [r["page"]["original_hits"] for r in item["later"]] == [0, 1, 1]
    assert [r["page"]["visible_from"] for r in item["later"]] == [3, 3, 3]


def test_a_parallel_request_never_counts_as_a_response_to_a_diagnostic():
    (item,) = _checks(_messages(_origin(), _later(), batch=2))
    assert not item["first_query"] and not item["later"]


def test_pod_names_cannot_be_interchanged_or_matched_by_service_alone():
    (item,) = _checks(_messages(_origin(), _later(other=True), _later()))
    assert item["first_query"] == [3]


@pytest.mark.parametrize("damage", ["excluded", "status", "echo", "id", "footer"])
def test_untrusted_empty_pages_cannot_anchor_the_chain(damage):
    msgs = _messages(_origin(excluded=1 if damage == "excluded" else 2), _later())
    reply = msgs[1]
    if damage == "status":
        reply["status"] = "success"
    elif damage == "echo":
        reply["content"] = reply["content"].replace(POD, "frontend-other", 1)
    elif damage == "id":
        reply["content"] = reply["content"].replace("tool_call_id", "other_field", 1)
    elif damage == "footer":
        reply["content"] = reply["content"].replace("Matched: 2", "Matched: 12")
    assert not _checks(msgs)


@pytest.mark.parametrize(
    "later",
    [
        _later("fake/app: " + INCLUDE, multi=True),
        _later("app: ", multi=True),
        _later("unrelated", include=INCLUDE),
        _later(include="(a+)+$"),
        _later(exclude="pattern"),
    ],
)
def test_an_unverified_page_cannot_replace_a_later_verified_match(later):
    (item,) = _checks(_messages(_origin(), later, _later()))
    assert item["first_query"] == [2] and item["first_rows"] == item["first_match"] == [3]
    assert "page" not in item["later"][0]


def test_removing_the_window_and_keeping_a_rolling_window_are_different():
    (item,) = _checks(_messages(_origin(), _later(window=False, total=3, available=3)))
    assert item["later"][0]["window"] == "removed"
    assert "取消了时间限制" in cli._filter_note(item) and "可能移动" not in cli._filter_note(item)


def test_bounds_are_compared_by_request_and_empty_endpoint_aliases_are_equivalent():
    from triage.decision_filters import _query

    origin, _ = empty(filter=INCLUDE, exclude_filter="pattern")
    assert _query({**origin, "end_time": ""}, origin)["window"] == "rolling"
    assert _query({**origin, "start_time": "-120"}, origin)["window"] == "changed"
    fixed = {**origin, "start_time": "2025-01-01T00:00:00Z", "end_time": "2025-01-01T00:01:00Z"}
    assert _query(fixed, fixed)["window"] == "same_fixed_request"
    assert _query(fixed, origin)["window"] == "changed"


def test_a_second_impossible_page_with_inconsistent_counts_cannot_blame_time():
    (item,) = _checks(_messages(_origin(), _origin(excluded=1)))
    assert item["later"][0]["filters"] == "impossible"
    assert "page" not in item["later"][0]
    assert "时间筛选" not in cli._filter_note(item)


def test_an_empty_first_followup_can_identify_time_as_the_next_thing_to_check():
    gap = empty(10, 10, 0, filter=None, exclude_filter=None, pod_name=POD)
    (item,) = _checks(_messages(_origin(), ("no_data", gap), _later()))
    assert item["first_query"] == [2] and item["first_rows"] == [3]
    assert item["later"][0]["page"]["stage"] == "time"
    assert "10 行" in cli._filter_note(item) and "时间筛选" in cli._filter_note(item)


@pytest.mark.parametrize("damage", ["hits", "page", "first", "early", "missing", "extra"])
def test_prefix_verifier_rejects_clock_changes_and_wrong_matches(damage):
    msgs = _messages(_origin(), _later("unrelated"), _later())
    report = decision_drift.locate(msgs, compacted=False)
    check = report["filter_checks"][0]
    if damage == "hits":
        check["later"][0]["page"]["original_hits"] = False
    elif damage == "page":
        check["later"][0]["page"]["visible_from"] = 2
    elif damage == "first":
        check["first_match"] = [2]
    elif damage == "early":
        check["visible_from"] = 1
    elif damage == "missing":
        del report["filter_checks"]
    elif damage == "extra":
        check["first_rows"].append(999)
    with pytest.raises(ValueError):
        cli._check_steps(msgs, report)
