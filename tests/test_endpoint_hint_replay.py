"""Validated feedback must not hide a retry, and a claimed hint must never authenticate itself."""

import json
from copy import deepcopy

import pytest
from test_endpoint_feedback import (
    BAD_IP,
    CASES,
    IP,
    META,
    PRIVATE,
    archived,
    feedback,
    metadata,
    query,
)
from test_endpoint_feedback_repro import original

from scripts import endpoint_retry_review, turn_replay_repro
from triage import endpoint_retry, holmes_io, tool_evidence, trajectory, turn_replay


def _views(raw):
    before = deepcopy(raw)
    indices = {call["tool_call_id"]: n for n, call in enumerate(raw["tool_calls"], 1)}
    review = trajectory.review(raw)
    screen = turn_replay.project(raw, review)
    assert screen["available"]
    observed = endpoint_retry.scan(
        holmes_io.history(raw), indices, replay_mode=raw.get("endpoint_feedback_mode")
    )
    assert raw == before
    assert not any(
        s in json.dumps([screen, observed]) for s in (PRIVATE, "endpoint_query_hint", "jq_expr", 'stderr": "jq')
    )
    return screen["events"], observed


@pytest.mark.parametrize("case", [item for item, _ in CASES])
def test_recomputed_hint_preserves_unannotated_observations_and_prefixes(case):
    raw = archived(case, case)
    baseline = original([case], [case])
    assert _views(raw) == _views(baseline)
    assert endpoint_retry_review.audit(raw) == endpoint_retry_review.audit(baseline)
    assert turn_replay_repro.check(raw) == turn_replay_repro.check(baseline)
    assert _views(raw)[0][0]["response"] == "verified"


def _history():
    return archived(query(IP, err=BAD_IP), query(IP, err=BAD_IP))


def test_verified_hint_uses_the_visible_body_even_if_the_archived_copy_disagrees():
    raw = _history()
    before = _views(raw)
    raw["tool_calls"][0]["result"] = {"data": "not visible", "params": {}, "status": "error"}
    rows, seen = _views(raw)
    assert (rows, seen) == before
    assert seen["decisions"][1]["previous_errors"] == [1]


@pytest.mark.parametrize(
    "change",
    [
        "missing_mode",
        "different_mode",
        "non_string_mode",
        "missing",
        "moved",
        "wrong_tool",
        "wrong_hint",
        "extra",
        "duplicate",
        "no_echo",
        "changed_args",
        "changed_body",
        "empty",
        "repeated_header",
    ],
)
def test_missing_or_conflicting_annotation_is_not_a_known_prior_error(change):
    raw = _history()
    msg = raw["messages"][3]
    head = msg["content"].split(META, 1)[0]
    meta, body = metadata(msg)
    if change == "missing_mode":
        del raw["endpoint_feedback_mode"]
    elif change == "different_mode":
        raw["endpoint_feedback_mode"] = "unknown"
    elif change == "non_string_mode":
        raw["endpoint_feedback_mode"] = False
    elif change == "missing":
        del meta[feedback.KEY]
    elif change == "moved":
        meta["tool_call_id"] = raw["messages"][5]["tool_call_id"]
    elif change == "wrong_tool":
        meta["tool_name"] = "kubernetes_tabular_query"
    elif change == "wrong_hint":
        meta[feedback.KEY] = feedback.PORTS
    elif change == "extra":
        meta["other"] = PRIVATE
    elif change == "no_echo":
        head = ""
    elif change == "changed_args":
        head = head.replace("endpointslices", "endpoints")
    elif change == "changed_body":
        body = query(IP)["result"]["data"]
    elif change == "empty":
        body = ""
    elif change == "repeated_header":
        body = msg["content"]
    header = json.dumps(meta)
    if change == "duplicate":
        header = header[:-1] + f',"{feedback.KEY}":{json.dumps(feedback.ADDRESS)}}}'
    msg["content"] = head + META + header + body
    events, seen = _views(raw)
    assert events[0]["response"] == "conflict" and "query_facts" not in events[0]
    assert seen["observations"][0]["category"] == "unverified"
    assert not seen["decisions"][1]["previous_errors"]


def test_cannot_mix_archive_hint_and_decision_local_check():
    msg = _history()["messages"][3]
    args = holmes_io.parse_object(_history()["messages"][2]["tool_calls"][0]["function"]["arguments"])
    key = (msg["content"], args, msg["tool_call_id"], msg["name"])
    assert tool_evidence.unpack(*key, replay_mode=feedback.MODE)[0] is None
    assert tool_evidence.unpack(*key)[0] == "header"
    assert tool_evidence.unpack(*key, endpoint_hint=feedback.ADDRESS, replay_mode=feedback.MODE)[0] == "header"


def test_corrupting_a_later_hint_cannot_invalidate_an_earlier_dispatch():
    raw = _history()
    baseline = _views(raw)
    msg = raw["messages"][5]
    msg["content"] = msg["content"].replace(feedback.ADDRESS, feedback.PORTS)
    events, changed = _views(raw)
    assert events[0] == baseline[0][0] and events[1]["response"] == "conflict"
    assert changed["decisions"] == baseline[1]["decisions"]
    assert changed["observations"][1]["category"] == "unverified"
