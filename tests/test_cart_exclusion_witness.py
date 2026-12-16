"""Veto an edit if the page cannot support the proposed comparison."""

import json

import pytest
from test_cart_exclusion import example
from test_cart_exclusion_retry import close_window, sample
from test_cart_reply_guards import _raw
from test_cart_rpc_rejection import CART, _pair
from test_visible_failures import REQ

from scripts import cart_exclusion_review
from triage import cart_exclusion_retry as retry


@pytest.mark.parametrize("other", ["desc", "DeSc", " desc", "desc ", "eSc ", " DESC "])
def test_required_rpc_separator_will_still_exclude_both_wrappers(other):
    args, body = sample(exclude=f"PiNG|{other}")
    assert retry.plan(args, body)["reason"] == "other_exclusion"
    assert retry._candidate(args, body) is None


@pytest.mark.parametrize("other", ["description", "desc_", "none", "none desc"])
def test_unseen_rpc_description_is_not_assumed(other):
    assert retry.plan(*sample(exclude=f"PiNG|{other}"))["action"] == "preview"


@pytest.mark.parametrize(
    "alternative",
    [
        "zzzz[0-9]",
        'http.resp.status":[0-9]',
        '"http.resp.status": 4[0-9][0-9]',
        "(request complete|warn)",
        "unseen.message",
        "irrelevant:(request complete|warn)",
        '"http.resp.status": 5[0-9][0-9]x',
        'http.resp.status":  [0-9]',
    ],
)
def test_a_common_rpc_branch_does_not_explain_the_displayed_completion(alternative):
    args, text = sample(include=f"rpc error|{alternative}")
    assert retry.accepts_both(args["filter"])
    assert retry.plan(args, text)["reason"] == "include"
    assert retry._candidate(args, text) is None


@pytest.mark.parametrize(
    "alternative",
    [
        'http.resp.status": [0-9]',
        '"http.resp.status": 5[0-9][0-9]',
        '"http.resp.status": [0-9][0-9][0-9]',
        "HTTP.RESP.STATUS",
        "request complete",
    ],
)
def test_known_line_witnesses_allow_a_preview(alternative):
    args, text = sample(include=f"rpc error|(info|warn)|{alternative}")
    assert retry.plan(args, text)["action"] == "preview"


def test_one_impossible_row_vetoes_a_preview():
    args, text = sample(include='rpc error|"http.resp.status": 5[0-9][0-9]', available=2, limit=4)
    assert retry.plan(args, text)["action"] == "preview"
    mixed = text.replace('"http.resp.status": 500', '"http.resp.status": 404', 1)
    assert retry.plan(args, mixed)["reason"] == "include"


@pytest.mark.parametrize("damage", ["after", "empty", "status", "clock"])
@pytest.mark.parametrize("extra", [True, False])
def test_ineligible_error_is_not_a_missing_row(damage, extra):
    error, done = _pair(CART)
    if damage == "empty":
        error["error"] = ""
    if damage == "status":
        error["http.resp.status"] = 400
    if damage == "clock":
        error["timestamp"] = "2026-01-02T14:01:58Z"
    rows = [done, error] if damage == "after" else [error, done]
    if extra:
        rows.append({**done, REQ: "another"})
    args, text = close_window(*example(*rows))
    args["limit"] = 10
    plan = retry.plan(args, text)
    assert plan["unpaired"] == 1 + extra
    assert plan["reason"] == "existing_error" and plan["action"] == "review"
    assert retry._candidate(args, text) is None
    assert "another" not in json.dumps(plan)


def test_inspection_requires_a_named_visible_cart_response_for_retry():
    raw = _raw(sample())
    raw["messages"][1].pop("name")
    _, (hit,) = cart_exclusion_review.audit(raw, include_retry=True)
    assert "retry" not in hit
