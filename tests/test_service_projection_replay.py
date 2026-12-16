"""Replay a Service comparison when the request's echoed reply becomes visible."""

import json
from copy import deepcopy

import pytest
from test_monitor_alignment import example as with_monitor
from test_service_projection_review import sample
from test_trajectory_timeline import _record_view

from scripts import turn_replay_repro
from triage import tool_evidence, trajectory, turn_replay


def _events(raw):
    before = deepcopy(raw)
    result = turn_replay.project(raw, trajectory.review(raw))
    assert result["available"] and raw == before
    events = result["events"]
    for word in ("private-query", "tool_call_id", ".metadata.name", ".spec.selector"):
        assert word not in json.dumps(events)
    return events


def test_service_fields_are_visible_only_on_return_and_earlier_caller_is_linked():
    raw = sample()
    first, second = _events(raw)
    assert (first["visible_from"], second["turn"], second["visible_from"]) == (2, 2, 3)
    assert "service_reply" not in first
    page = second["service_reply"]
    assert page == {
        "rows": 1,
        "ports": {"not_projected": 1},
        "differences": [
            {
                "service": "shippingservice",
                "selected_app": "paymentservice",
                "expected_app": "shippingservice",
                "changed": True,
                "ports": "not_projected",
                "prior_cart_calls": [
                    {"call": 1, "visible_from": 2, "rpc": "shippingservice.GetQuote", "code": "Unavailable"}
                ],
            }
        ],
    }
    assert "service_reply" not in turn_replay_repro._request_fields(second)
    assert turn_replay_repro.check(raw)["prefix_checks"] == 3


def test_changing_archive_or_final_text_cannot_change_what_was_visible():
    raw = sample()
    events = _events(raw)
    for call in raw["tool_calls"]:
        call["result"] = {"status": "error", "data": "invalid", "params": {}}
    raw["messages"][-1]["content"] = raw["result"] = "invalid"
    assert _events(raw) == events
    raw["tool_calls"].reverse()
    page = _events(raw)[0]["service_reply"]
    assert page["differences"][0]["prior_cart_calls"][0]["call"] == 2


@pytest.mark.parametrize("order", ["later", "same", "same_reversed", "pending", "other_service"])
def test_no_caller_matching_by_the_final_history(order):
    raw = sample("paymentservice", "shippingservice") if order == "other_service" else sample()
    first, a, second, b, final = raw["messages"]
    if order == "later":
        raw["messages"] = [second, b, first, a, final]
    if order.startswith("same"):
        first["tool_calls"].extend(second["tool_calls"])
        raw["messages"] = [first, a, b, final] if order == "same" else [first, b, a, final]
    if order == "pending":
        raw["messages"] = [first, second, a, b, final]
    _, query = _events(raw)
    assert query["service_reply"]["differences"][0]["prior_cart_calls"] == []
    assert turn_replay_repro.check(raw)["prefix_checks"] >= 2


@pytest.mark.parametrize(
    "defect", ["bare", "id", "args", "stderr", "malformed", "failed", "error", "status", "result", "scope"]
)
def test_query_must_be_visible_in_full_and_coherent(defect):
    raw = sample()
    msg = raw["messages"][3]
    if defect == "bare":
        msg["content"] = tool_evidence._META + msg["content"].split(tool_evidence._META)[1]
    elif defect in ("id", "args", "stderr", "result", "scope"):
        old, new = {
            "id": ("private-query", "different"),
            "args": ("boutique", "other"),
            "stderr": ('"stderr": null', '"stderr": "unknown"'),
            "result": ('"matches_found": 1', '"matches_found": true'),
            "scope": ('"api_version": "v1"', '"api_version": "apps/v1"'),
        }[defect]
        msg["content"] = msg["content"].replace(old, new, 1)
    elif defect == "malformed":
        msg["content"] += " {}"
    elif defect == "failed":
        msg["return_code"] = 1
    elif defect == "error":
        msg["error"] = "problem"
    else:
        msg["status"] = "error"
    assert "service_reply" not in _events(raw)[1]


def test_aligned_selectors_stay_aggregate_and_do_not_link_an_error():
    _, query = _events(sample(app="shippingservice"))
    assert query["service_reply"] == {"rows": 1, "ports": {"not_projected": 1}, "differences": []}


@pytest.mark.parametrize("audit", [True, False])
def test_only_the_query_view_includes_the_comparison(tmp_path, audit):
    raw = sample()
    if audit:
        capture = with_monitor()
        raw.update({k: capture[k] for k in ("before", "frame", "prompt_version")})
        raw["messages"].insert(0, capture["messages"][0])
    normal = _record_view(tmp_path, raw, include_audit=audit)
    expanded = _record_view(tmp_path, raw, include_audit=audit, include_queries=True)
    assert "service_reply" not in json.dumps(normal)
    assert "service_reply" not in json.dumps(expanded["events"])
    assert normal["events"] == expanded["events"]
    events = expanded["replay"]["events"]
    assert events[1]["service_reply"] == _events(raw)[1]["service_reply"]
    assert events[0]["cart_reply"]["caller"]
    assert "private-query" not in json.dumps(expanded)
