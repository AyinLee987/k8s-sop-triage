"""Only same-decision and earlier configuration evidence can accompany a slice reply."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import sequence
from test_monitor_alignment import example as with_monitor
from test_trajectory_timeline import _record_view

from scripts import endpoint_overlap_review, turn_replay_repro
from triage import tool_evidence, trajectory, turn_replay


def _events(raw):
    before = deepcopy(raw)
    projection = turn_replay.project(raw, trajectory.review(raw))
    assert projection["available"] and raw == before
    events = projection["events"]
    text = json.dumps(events)
    for secret in (
        "fixture-member",
        "slice-query",
        "service-query",
        "192.0.2.",
        "targetRef",
        "kubernetes.io",
        ".metadata",
    ):
        assert secret not in text
    return events


@pytest.mark.parametrize("order", ["prior", "later", "same_decision", "while_pending"])
@pytest.mark.parametrize("reversed_archive", [False, True])
def test_time_coordinates_survive_archive_order_and_suffix_replacement(order, reversed_archive):
    raw = sequence(order, peer="paymentservice")
    if reversed_archive:
        raw["tool_calls"].reverse()
    events = _events(raw)
    (event,) = [e for e in events if "overlap_reply" in e]
    page = event["overlap_reply"]
    assert "overlap_reply" not in turn_replay_repro._request_fields(event)
    assert page["ready_members"] == 2
    (pair,) = page["pairs"]
    (offline,) = endpoint_overlap_review.audit(raw)
    assert offline == {
        **page,
        "state": "checked",
        "call": event["call"],
        "turn": event["turn"],
        "visible_from": event["visible_from"],
    }
    if order == "later":
        assert pair["selector_checks"] == []
    else:
        (check,) = pair["selector_checks"]
        assert check["timing"] == order and check["peer_selector"] == "same_app"
        service = events[check["call"] - 1]
        assert service["visible_from"] == check["visible_from"] <= event["visible_from"]
        assert service["service_reply"]["differences"][0]["prior_cart_calls"][0]["call"] == (
            3 if reversed_archive else 1
        )
    assert turn_replay_repro.check(raw)["prefix_checks"] >= 3


def test_body_and_prior_visible_selector_remain_when_archive_or_final_report_is_lost():
    raw = sequence()
    events = _events(raw)
    for call in raw["tool_calls"]:
        call["result"] = {"status": "error", "data": "other", "params": {}}
    raw["result"] = raw["messages"][-1]["content"] = "unparseable"
    assert _events(raw) == events
    assert not endpoint_overlap_review.audit(raw)


@pytest.mark.parametrize("target", ["service", "slice"])
@pytest.mark.parametrize("change", ["bare", "id", "return", "error", "status", "label"])
def test_conflicted_or_non_echoed_reply_cannot_supply_shared_evidence(target, change):
    raw = sequence()
    msg = raw["messages"][3 if target == "service" else 5]
    if change == "bare":
        msg["content"] = tool_evidence._META + msg["content"].split(tool_evidence._META)[1]
    elif change == "id":
        msg["content"] = msg["content"].replace(msg["tool_call_id"], "different")
    elif change == "return":
        msg["return_code"] = False
    elif change == "error":
        msg["error"] = "failed"
    elif change == "status":
        msg["status"] = "no_data"
    else:
        msg["content"] = msg["content"].replace("boutique", "unknown", 1)
    _, service, slice_event = _events(raw)
    if target == "service":
        assert "service_reply" not in service
        assert slice_event["overlap_reply"]["pairs"][0]["selector_checks"] == []
    else:
        assert "overlap_reply" not in slice_event and "service_reply" in service


@pytest.mark.parametrize("monitor", [False, True])
def test_query_opt_in_and_data_minimization(tmp_path, monitor):
    raw = sequence()
    if monitor:
        capture = with_monitor()
        raw.update({k: capture[k] for k in ("before", "frame", "prompt_version")})
        raw["messages"].insert(0, capture["messages"][0])
    baseline = _record_view(tmp_path, raw, include_audit=monitor)
    rich = _record_view(tmp_path, raw, include_audit=monitor, include_queries=True)
    assert "overlap_reply" not in json.dumps(baseline)
    assert baseline["events"] == rich["events"]
    source = _events(raw)[-1]
    last = rich["replay"]["events"][-1]
    assert last["overlap_reply"] == source["overlap_reply"]
    assert last["endpoint_reply"]["counts"]["ready_addressed"] == 2
    assert last["overlap_reply"]["pairs"][0]["selector_checks"][0]["peer_selector"] == "not_observed"
    for secret in ("192.0.2.", "fixture-member", "slice-query", "targetRef"):
        assert secret not in json.dumps(rich)
