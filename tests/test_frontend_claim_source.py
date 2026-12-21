"""Provenance of business rows used by running and archived latency reviews."""

import pytest
from test_cart_reply_guards import _page
from test_decision_scope import _card
from test_failure_timing import card, cart, inspect, ok
from test_incident_latency import parts, sample
from test_log_funnel import POD

from triage import claim_focus, decision_review, incident_scope


@pytest.mark.parametrize(
    "key", ["app", "hostname", "namespace", "pod", "pod_name", "container", "container_name"]
)
@pytest.mark.parametrize("position", [0, 1])
def test_same_conflicting_refusal_cannot_support_an_offline_edit(key, position):
    rows = list(_card())
    rows[position][key] = "other"
    raw = sample(True, first=_page(*rows))
    history = raw["messages"]
    assert not incident_scope.review(history[:-1])
    assert not decision_review.review(history).get("symptom_check")
    assert claim_focus.project(raw)["state"] == "unchanged"
    _, draft = parts(raw)
    assert not any(e["code"] == "latency_contribution" for e in (draft or {}).get("edits", []))


@pytest.mark.parametrize(
    "key", ["app", "hostname", "namespace", "pod", "pod_name", "container", "container_name"]
)
@pytest.mark.parametrize("side", ["card", "cart", "success"])
def test_inconsistent_failed_or_successful_source_cannot_supply_comparison(key, side):
    rows = cart() if side == "cart" else card()
    checkout = [ok(11, ms=502)]
    assert inspect(rows, checkout)
    (checkout if side == "success" else rows)[0][key] = "other"
    result = inspect(rows, checkout)
    if side == "success":
        assert result["failed"]["count"] == 1
        assert result["checkout"]["count"] == 0 and result["checkout"]["max_ms"] is None
    else:
        assert not result


def test_explicit_matching_fields_preserve_both_review_paths():
    rows = [
        dict(r, app="frontend", hostname=POD, namespace="boutique", pod=POD, container_name="server")
        for r in _card()
    ]
    raw = sample(True, first=_page(*rows))
    assert incident_scope.review(raw["messages"][:-1])
    assert decision_review.review(raw["messages"]).get("symptom_check")
    assert claim_focus.project(raw)["state"] == "separated"
    assert [e["code"] for e in parts(raw)[1]["edits"]] == ["latency_contribution"]


@pytest.mark.parametrize(
    "key", ["app", "hostname", "namespace", "pod", "pod_name", "container", "container_name"]
)
@pytest.mark.parametrize("reverse", [False, True])
def test_wrong_source_does_not_make_a_same_id_contradiction_disappear(key, reverse):
    e, d = _card()
    valid = _page(e, d)
    conflict = _page({**d, key: "wrong", "http.resp.status": 200})
    first, second = (conflict, valid) if reverse else (valid, conflict)
    raw = sample(True, first=first, other=[second])
    assert not incident_scope.review(raw["messages"][:-1])
    assert claim_focus.project(raw)["state"] == "unchanged"
    assert not any(e["code"] == "latency_contribution" for e in (parts(raw)[1] or {}).get("edits", []))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("code", [500, 200])
def test_mixed_pages_can_contradict_but_cannot_establish_an_event(code, reverse):
    e, d = _card()
    unrelated = {**d, "http.req.id": "different", "app": "other"}
    mixed = _page(unrelated, {**d, "http.resp.status": code})
    first, second = (mixed, _page(e, d)) if reverse else (_page(e, d), mixed)
    raw = sample(True, first=first, other=[second])
    assert (claim_focus.project(raw)["state"] == "separated") is (code == 500)
    only = sample(True, first=_page(unrelated, e, d))
    assert claim_focus.project(only)["state"] == "unchanged"


@pytest.mark.parametrize("reverse", [False, True])
def test_wrong_origin_on_success_can_only_veto_that_specific_control(reverse):
    success = ok(11, ms=502)
    other = ok(12, ms=302)
    bad = {**success, "hostname": "wrong"}
    pages = [[success, other], [bad]]
    result = inspect(card(), *(reversed(pages) if reverse else pages))
    assert result["failed"]["count"] == 1
    checkout = result["checkout"]
    assert checkout["count"] == 1 and checkout["missing"] == 1 and checkout["max_ms"] == 302
    assert [p["call"] for p in checkout["conflict_pages"]] == [2, 3]
    assert result["draft"] is None


def test_an_unverified_reply_is_not_a_veto():
    e, d = _card()
    raw = sample(True, first=_page(e, d), other=[_page({**d, "app": "other", "http.resp.status": 200})])
    raw["messages"][4]["status"] = "error"
    raw["tool_calls"][1]["result"]["status"] = "error"
    assert claim_focus.project(raw)["state"] == "separated"
