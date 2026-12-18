"""Reconcile independent client/body and issue counts without real requests or labels."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_log_arguments import FIXED
from test_log_end_time import _ERROR, _failure
from test_query_comparison import DENIED, entry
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
