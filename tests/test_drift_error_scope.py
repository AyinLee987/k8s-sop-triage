"""Reconcile independent client/body and issue counts without real requests or labels."""

import json
from copy import deepcopy

import pytest
from test_decision_selectors import _error as _selector_error
from test_endpoint_query import BAD_IP, IP, query
from test_log_arguments import FIXED
from test_log_end_time import _ERROR, _failure
from test_query_comparison import DENIED, entry
from test_table_columns import (
    _APP,
    _IMAGE_ERROR,
    _LABEL,
    _LABEL_ERROR,
    _SECOND,
    _SERVICE_ERROR,
    _service,
    _table,
)
from test_table_literals import table
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import drift_error_scope as scope


def _audit(raw):
    before = deepcopy(raw)
    data = scope.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    text = json.dumps(data)
    assert not any(
        word in text for word in ("tool_call_id", "Unknown string", "private", "boutique", "params")
    )
    return data


def _time():
    return result(params={**FIXED, "end_time": "null"}, status="error", body=_ERROR + ":\n\n")


def test_original_time_error_survives_reverse_archive_order():
    view = _audit(_failure())
    assert view["errors"] == [
        {"turn": 1, "issued": 1, "visible_from": 2, "original": False, "category": "time", "layer": "client"}
    ]
    assert view["time_drafts"] == [{"issued": 1, "turn": 1}]
    assert view["issue_turns"] == []


def test_parallel_mixed_types_deduplicated_per_investigation():
    raw = _raw([_time(), query(IP, err=BAD_IP), entry(error=DENIED)], [_time()])
    for i in (0, 3):
        raw["tool_calls"][i]["result"].update(error=_ERROR, data=None)
    raw["messages"][3:6] = reversed(raw["messages"][3:6])
    raw["tool_calls"].reverse()
    view = _audit(raw)
    assert [e["issued"] for e in view["errors"]] == [1, 2, 3, 4]
    assert [e["original"] for e in view["errors"]] == [False, True, False, False]
    report = scope.summarize({"example": view})
    assert report["totals"]["time_drafts"] == 2
    assert report["totals"]["with_time_turns"] == 2
    all_failures = report["by_layer"]["all"]
    assert all_failures["failures"] == 4 and all_failures["arrival_turns"] == 2
    assert all_failures["issue_overlap"] == 0 and all_failures["with_time_overlap"] == 1
    assert report["by_layer"]["body"]["failures"] == 2
    assert report["by_layer"]["original"]["failures"] == 1


@pytest.mark.parametrize(
    "damage", ["id", "status", "code", "error", "echo", "duplicate", "tool", "wrong_name", "metadata", "body"]
)
def test_mismatched_archive_cannot_certify_a_log_error(damage):
    raw = _failure()
    client = raw["tool_calls"][1]
    saved = client["result"]
    reply = next(m for m in raw["messages"] if m.get("tool_call_id") == client["tool_call_id"])
    if damage == "id":
        client["tool_call_id"] = "wrong"
    elif damage == "status":
        saved["status"] = "success"
    elif damage == "code":
        client["return_code"] = False
    elif damage == "error":
        saved["error"] = "not a time diagnosis"
    elif damage == "echo":
        saved["params"]["end_time"] = None
    elif damage == "duplicate":
        raw["tool_calls"].append(deepcopy(client))
    elif damage == "tool":
        client["tool_name"] = "kubernetes_jq_query"
    elif damage == "wrong_name":
        reply["name"] = "other"
    elif damage == "metadata":
        reply["status"] = "success"
    else:
        reply["content"] += "unverified"
    with pytest.raises((ValueError, KeyError)):
        _audit(raw)


@pytest.mark.parametrize("empty", [True, False])
def test_success_or_empty_result_is_not_a_query_failure(empty):
    view = _audit(_raw([entry(rows=0 if empty else 1)]))
    assert not view["errors"] and view["queries"] == 1


def test_an_unflagged_logging_peer_must_also_bind_to_the_transcript():
    raw = _failure()
    peer = raw["tool_calls"][0]
    reply = next(m for m in raw["messages"] if m.get("tool_call_id") == peer["tool_call_id"])
    reply["content"] += "unverified"
    with pytest.raises(ValueError):
        _audit(raw)


@pytest.mark.parametrize("damage", ["hidden", "archive", "extra", "status"])
def test_query_body_failure_requires_both_readers_to_agree(damage):
    raw = _raw([query(IP, err=BAD_IP)])
    result = raw["tool_calls"][0]["result"]
    if damage == "hidden":
        raw["messages"][3]["content"] += "tail"
    elif damage == "archive":
        result["data"] = "{}"
    elif damage == "extra":
        raw["messages"][3]["data"] = "extra"
    else:
        result["status"] = "error"
    with pytest.raises(ValueError):
        _audit(raw)


def test_numeric_index_error_leaves_the_entire_original_schema_unchanged():
    row = _audit(_raw([_table("deployments", _SECOND, error=_IMAGE_ERROR)]))
    assert set(row) == {"decisions", "calls", "queries", "logs", "errors", "issue_turns", "time_drafts"}
    report = scope.summarize({"numeric": row})
    assert set(report) == {"version", "totals", "categories", "by_layer", "records"}
    assert report["categories"] == {"columns": 1}
    assert report["totals"]["with_time_turns"] == 0
    assert report["by_layer"]["all"] == {
        "failures": 1,
        "runs": 1,
        "arrival_turns": 1,
        "issue_overlap": 0,
        "with_time_overlap": 0,
    }


def test_simultaneous_columns_and_reversed_receipts_still_count_one_decision():
    raw = _raw([_service(), _table("endpointslices", _LABEL, error=_LABEL_ERROR)])
    raw["messages"][3:5] = reversed(raw["messages"][3:5])
    raw["tool_calls"].reverse()
    row = _audit(raw)
    assert row["column_drafts"] == [
        {"turn": 1, "issued": 1, "columns": [2, 4], "visible_from": 2},
        {"turn": 1, "issued": 2, "columns": [1], "visible_from": 2},
    ]
    report = scope.summarize({"example": row})
    assert report["column_scope"] == {
        "drafts": 2,
        "columns": 3,
        "matched": 2,
        "with_column_turns": 1,
        "with_column_runs": 1,
        "with_column_overlap": {"original": 0, "client": 0, "body": 0, "all": 0},
    }
    assert report["totals"]["with_time_turns"] == 0


@pytest.mark.parametrize("unrelated", [None, _IMAGE_ERROR, _SERVICE_ERROR])
def test_a_later_matching_failure_never_confirms_an_earlier_guess(unrelated):
    first = _table("services", _APP, error=unrelated)
    later = _table("services", _APP, error="error: invalid array index .spec.selector.app")
    row = _audit(_raw([first], [later]))
    assert row["column_drafts"] == [
        {"turn": 1, "issued": 1, "columns": [1]},
        {"turn": 2, "issued": 2, "columns": [1], "visible_from": 3},
    ]
    extended = scope.summarize({"example": row})["column_scope"]
    assert extended["matched"] == 1 and extended["with_column_turns"] == 2
    assert extended["with_column_overlap"]["all"] == int(unrelated is not None)


def test_overlap_is_at_receipt_time_and_deduplicated_against_time_and_other_runs():
    mixed = _raw([_time(), query(IP, err=BAD_IP)], [_service(), _time()])
    for i in (0, 3):
        mixed["tool_calls"][i]["result"].update(error=_ERROR, data=None)
    records = {
        "both": _audit(mixed),
        "no_columns": _audit(_failure()),
        "new": _audit(_raw([query(IP, err=BAD_IP)], [_service()])),
    }
    report = scope.summarize(records)
    assert report["column_scope"] == {
        "drafts": 2,
        "columns": 4,
        "matched": 2,
        "with_column_turns": 4,
        "with_column_runs": 3,
        "with_column_overlap": {"original": 2, "client": 1, "body": 2, "all": 2},
    }
    assert report["by_layer"]["all"]["with_time_overlap"] == 1
    baseline = deepcopy(records)
    for row in baseline.values():
        row.pop("column_drafts", None)
    del report["column_scope"]
    report["records"] = baseline
    assert report == scope.summarize(baseline)


def test_column_confirmation_cannot_survive_archive_substitution():
    raw = _raw([_service()])
    result = raw["tool_calls"][0]["result"]
    result["data"] = result["data"].replace(_SERVICE_ERROR, _IMAGE_ERROR)
    with pytest.raises(ValueError):
        _audit(raw)


def test_selector_drafts_share_dispatch_and_turn_but_not_a_diagnostic_with_columns():
    both = _table("pods", _APP, field="null", error=_selector_error())
    other = table(field="metadata.name", error=_selector_error("metadata.name"))
    mixed = _raw([_time(), both], [other])
    mixed["tool_calls"][0]["result"].update(error=_ERROR, data=None)
    mixed["tool_calls"].reverse()
    row = _audit(mixed)
    assert row["selector_drafts"] == [
        {"turn": 1, "issued": 2, "selector": "literal_null", "visible_from": 2},
        {"turn": 2, "issued": 3, "selector": "missing_operator", "visible_from": 3},
    ]
    assert row["column_drafts"] == [{"turn": 1, "issued": 2, "columns": [1]}]
    records = {"mixed": row, "columns_only": _audit(_raw([_service()]))}
    report = scope.summarize(records)
    assert report.pop("action_scope") == {
        "selector_drafts": 2,
        "selector_matched": 2,
        "table_drafts": 3,
        "table_matched": 3,
        "action_turns": 3,
        "action_runs": 2,
        "action_overlap": {"original": 1, "client": 1, "body": 1, "all": 1},
    }
    baseline = deepcopy(records)
    del baseline["mixed"]["selector_drafts"]
    report["records"] = baseline
    assert report == scope.summarize(baseline)


@pytest.mark.parametrize("unrelated", [None, _selector_error("metadata.name")])
def test_only_exact_selector_receipt_confirms_its_own_request(unrelated):
    first = table(field="null", error=unrelated)
    peer = table(field="null", error=_selector_error())
    row = _audit(_raw([first, peer]))
    assert row["selector_drafts"] == [
        {"turn": 1, "issued": 1, "selector": "literal_null"},
        {"turn": 1, "issued": 2, "selector": "literal_null", "visible_from": 2},
    ]
    report = scope.summarize({"example": row})
    assert "column_scope" not in report
    actions = report["action_scope"]
    assert actions["table_drafts"] == 2 and actions["selector_matched"] == 1
    assert actions["action_turns"] == 1 and actions["action_overlap"]["all"] == 0
