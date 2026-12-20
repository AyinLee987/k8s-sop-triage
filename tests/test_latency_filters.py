"""A request echo and agreeing footer do not establish the displayed frontend rows."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_decision_scope import _card
from test_failure_timing import cart
from test_incident_latency import check, sample
from test_incident_scope import _case
from test_log_funnel import STAMP, page

from triage import (
    decision_drift,
    decision_previews,
    decision_review,
    incident_scope,
    latency_filters,
)

SERVER = '"http.resp.status": 5[0-9][0-9]'
CLIENT = SERVER.replace("5[", "4[")


def selected(rows, include, exclude="health"):
    n = len(rows)
    params, body = page(
        total=n + 2,
        matched=n + 2,
        excluded=2,
        available=n,
        include=include,
        exclude=exclude,
        limit=n + 2,
        window=False,
    )
    footer = body.split("\n", n)[-1].replace(STAMP, "2026-01-02T14:03:00Z")
    return params, "\n".join([*(json.dumps(row) for row in rows), footer])


def verify(raw, expected):
    before = deepcopy(raw)
    h = raw["messages"]
    note = decision_review.review(h)
    assert note["state"] == "answer" and bool(note.get("symptom_check")) is expected
    step = decision_drift.pending(h, compacted=False)
    assert step and bool(step.get("answer_evidence")) is expected
    assert any(e["kind"] == "scope_conflict" for e in step["events"]) is expected
    prompt = raw.get("prompt") or h[0]["content"]
    for evidence in (True, False):
        summary = decision_previews.inspect(h, prompt=prompt, evidence=evidence)
        assert bool(summary.get("scope_location")) is (expected and evidence)
        assert bool(summary["answer"]) is expected
    located, _ = check(raw)
    assert bool(located) is expected
    if located:
        assert located["excluded"] is None
    assert raw == before


@pytest.mark.parametrize(
    "include,exclude,allowed",
    [
        (SERVER, "health", True),
        (SERVER + "|rpc error", "health", True),
        (CLIENT + "|rpc error", "health", False),
        (CLIENT + "|request complete", "health", True),
        ("request complete", "health", True),
        ("REQUEST COMPLETE", "health", True),
        ("missing", "health", False),
        ("complete", "health|request complete", False),
        ("complete", "health|REQUEST COMPLETE", False),
        ("complete", "h.*h", False),
        ("(?:request|error)", "health", False),
        ("(mis|sing)done|" + CLIENT, "health", False),
        (SERVER + "|not(a|b", "health", False),
    ],
)
@pytest.mark.parametrize("parallel", [True, False])
def test_all_decision_surfaces_use_the_same_source(include, exclude, allowed, parallel):
    raw = sample(False, first=selected(cart(), include, exclude))
    if parallel:
        user, first, a, second, b, draft = raw["messages"]
        first["tool_calls"].extend(second["tool_calls"])
        raw["messages"] = [user, first, b, a, draft]
        raw["tool_calls"].reverse()
    verify(raw, allowed)


@pytest.mark.parametrize(
    "include,allowed", [("request complete", False), ("request complete|request error", True)]
)
def test_check_both_rows_of_a_card_refusal_in_the_running_incident(include, allowed):
    history = _case(selected(_card(), include))
    assert bool(incident_scope.review(history)) is allowed
    assert (incident_scope.inspect(history)["state"] == "check_scope") is allowed


def test_do_not_select_a_winner_by_discarding_a_contradiction():
    rows = cart()
    other = [{**r, "http.req.id": f"another-{i}"} for i, r in enumerate(rows)]
    raw = sample(False, first=selected(rows, SERVER), other=[selected(other, CLIENT)])
    verify(raw, False)
    conflict = {**rows[0], "http.resp.status": 200}
    verify(sample(False, first=_page(*rows), other=[selected([conflict], CLIENT)]), False)


def test_one_unmatched_row_vetoes_the_page_and_a_pod_label_cannot_supply_a_hit():
    verify(sample(False, first=selected([*cart(), {"message": "other"}], SERVER)), False)
    params = {"pod_name": "frontend-test-private", "filter": "private", "exclude_filter": None}
    assert not latency_filters.admitted(
        params, 'frontend-test-private/server: {"message":"request complete"}'
    )
