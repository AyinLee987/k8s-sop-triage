"""No projection-only retry can repair a mutually exclusive selection."""

from copy import deepcopy

import pytest
from field_preflight_replay import cases, observe, prefix
from field_selector_replay import _A, _B, _SEL
from test_endpoint_dispatch import FIRST, SECOND, _bad
from test_tool_localization_query import _raw

from triage import (
    decision_pair,
    decision_review,
    dispatch_review,
    endpoint_query,
    endpoint_scope,
)


@pytest.mark.parametrize("target,selector,condition,wrapped", tuple(cases()))
def test_never_look_past_pending_selection(target, selector, condition, wrapped):
    messages = prefix(selector, condition, wrapped)
    expected = {"blocked": "selector_conflict", "unverified": "selector_unverified", "eligible": "adopted"}[
        target
    ]
    assert observe(messages) == expected
    if expected == "adopted":
        return
    review = decision_review.review(messages)
    assert review["candidate"]["state"] != "candidate"
    (notice,) = review["notices"]
    assert notice["issued"] == 2 and notice["prior"] == [1] and notice["position"] == 1
    assert notice["reason"] == expected and "筛选" in notice["advice"]
    assert all(
        v not in repr(review) for v in ("paymentservice", "shippingservice", "zone", "metadata", "jq_expr")
    )
    for key in ("thought_signature", "pending_approval"):
        stale = deepcopy(messages)
        stale[-1][key] = "unsigned"
        assert decision_review.review(stale)["state"] == "invalid"


@pytest.mark.parametrize(
    "predicate,field,expected",
    [
        (_B + ' or .metadata.name=="blue"', None, None),
        (_B + ' or .metadata.name=="blue"', "metadata.name!=blue", "selector_conflict"),
        (_B + ' or .metadata.name=="blue"', "metadata.name=red", "selector_conflict"),
        (_B + ' or .metadata.name=="blue"', "metadata.name=blue", None),
        (_A + ' or .metadata.name=="blue"', "metadata.name!=blue", None),
        (_B + ' or .metadata.labels["zone"]=="north"', None, None),
        (_B, "metadata.uid=other", "selector_unverified"),
        (_A, "metadata.namespace=other", "selector_unverified"),
    ],
)
def test_names_and_label_disjunctions(predicate, field, expected):
    text = FIRST.replace("|", f"|select({predicate})|", 1)
    params = {"jq_expr": text, "label_selector": _SEL, "field_selector": field, "namespace": "boutique"}
    assert endpoint_scope.pending_issue(params, endpoint_query._projection(text)) == expected


@pytest.mark.parametrize("condition,matched", [(_A, True), (_B, False)])
def test_unreachable_index_error_cannot_confirm_the_selector_warning(condition, matched):
    import json

    def request(expr):
        call = _bad(expr.replace("|", f"|select({condition})|", 1))
        res = call["result"]
        body = json.loads(res["data"])
        body["scope"]["label_selector"] = res["params"]["label_selector"] = _SEL
        res["data"] = json.dumps(body)
        return call

    history = _raw([request(FIRST)], [request(SECOND)])["messages"][:-1]
    note = decision_pair.inspect(history)
    assert note["state"] == "reviewed" and bool(note["matches"]) == matched
    action = dispatch_review.plan(history[:-1]).items[0].summary
    assert action["action"] == ("preview" if matched else "verify")
