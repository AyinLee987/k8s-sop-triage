"""The failed request and every successful comparison need independent page witnesses."""

from copy import deepcopy

import pytest
from test_failure_timing import cart, ok
from test_incident_latency import parts, sample
from test_latency_filters import CLIENT, SERVER, selected

from triage import (
    claim_focus,
    decision_review,
    failure_timing,
    frontend_failures,
    incident_latency,
    latency_filters,
    symptom_scope,
)


def inspect(raw, *, valid_failure, valid_comparison):
    before = deepcopy(raw)
    trace, draft = parts(raw)
    scope = symptom_scope.inspect(raw, trace, frontend_failures.evidence(raw, trace["events"]))
    assert bool(scope["separate"]) is valid_failure
    assert bool(decision_review.review(raw["messages"]).get("symptom_check")) is valid_failure
    eligible = valid_failure and valid_comparison
    timing = failure_timing.inspect(raw, trace, scope)
    assert bool(timing) is eligible
    edits = (draft or {}).get("edits", [])
    assert any(e["code"] == "latency_contribution" for e in edits) is eligible
    assert (claim_focus.project(raw)["state"] == "separated") is eligible
    assert bool(incident_latency.inspect(raw, trace, draft)) is eligible
    if timing and len(raw["tool_calls"]) == 3:
        assert timing["checkout"]["count"] == 2
    assert raw == before


@pytest.mark.parametrize(
    "include,exclude,valid",
    [
        ('/cart/checkout",.*took_ms', "health", True),
        ('placing order|order placed|/cart/checkout",.*took_ms', "health", True),
        ('took_ms.*/cart/checkout",', "health", False),
        ("request complete", "health", True),
        ("absent", "health", False),
        ("request complete", "health|checkout", False),
        ("^.*request.*complete", "health", False),
        (SERVER.replace("5[", "2["), "health", True),
        (CLIENT, "health", False),
    ],
)
@pytest.mark.parametrize("reorder", [False, True])
def test_one_unverified_success_disables_comparison_even_with_another_valid_page(
    include, exclude, valid, reorder
):
    raw = sample(False, other=[selected([ok(15, ms=504)], include, exclude)])
    if reorder:
        raw["tool_calls"].reverse()
        user, first, a, second, b, third, c, draft = raw["messages"]
        first["tool_calls"].extend(second["tool_calls"] + third["tool_calls"])
        raw["messages"] = [user, first, c, a, b, draft]
    inspect(raw, valid_failure=True, valid_comparison=valid)


@pytest.mark.parametrize(
    "include,exclude,valid",
    [
        (SERVER, "health", True),
        (CLIENT, "health", False),
        ("request.*complete", "health", True),
        ("missing", "health", False),
        ("complete", "health|request complete", False),
    ],
)
def test_invalid_failure_cannot_separate_the_cause_or_create_an_offline_edit(include, exclude, valid):
    inspect(
        sample(False, first=selected(cart(), include, exclude)), valid_failure=valid, valid_comparison=True
    )


def test_unrelated_unverified_page_is_never_a_comparison():
    other = selected([{"message": "unrelated"}], "missing")
    raw = sample(False, other=[other])
    raw["tool_calls"].reverse()
    t, d = parts(raw)
    assert incident_latency.inspect(raw, t, d)
    assert claim_focus.project(raw)["failure"]["calls"] == [1, 3]


@pytest.mark.parametrize(
    "expr,body,valid",
    [
        ("one.*two", "ONE TWO", True),
        ("one.*two", "two one", False),
        ("one.*two", "one\ntwo", False),
        ("one.*two", "onetwo", True),
        ("abc.*bc", "abc", False),
        ("one.*two|other", "one two\nother", True),
        ("one.*two|other", "one two\nneither", False),
        ("one.*two|", "one two", False),
        ("one.*two.*three", "one two three", False),
        ("one.*(two|other)", "one other", False),
        ("one.*two|(?s)", "one two", False),
        ("private.*two", "private/server: two", False),
        (["one"], "one", False),
    ],
)
def test_only_nonoverlapping_literals_on_each_original_body_line(expr, body, valid):
    assert latency_filters.admitted({"pod_name": "private", "filter": expr}, body) is valid
