"""Counterfactual declarations are not replayed as new investigation steps."""

import json
from copy import deepcopy

import pytest
from test_decision_assertion import CODE, _case, _page, pair

from scripts import drift_assertion_trial as trial
from triage import tool_coach


def _inputs():
    rows = _case(_page(pair("private-other", **{CODE: 200})[1]), _page(*pair(), omitted=7))
    rows[0]["tool_calls"] += rows.pop(2)["tool_calls"]
    rows[1], rows[2] = rows[2], rows[1]
    rows[-1]["content"] = None
    pos, req, reply = tool_coach._arrivals(rows[:-1])[1]
    parts = trial.cart_request_review._page(req, reply)
    params, body, _, _ = parts
    reference = {**trial._reference(body, params["pod_name"]), "omitted": 7}
    return rows, pos, reference, req["id"]


def test_literal_archival_count_and_both_claim_directions_do_not_leak():
    args = _inputs()
    before = deepcopy(args)
    assert args[1] == {"turn": 1, "issued": 2, "visible_from": 2}
    assert args[2] == {"shown": 2, "completions": 1, "first_500_line": 2, "omitted": 7}
    assert trial._probe(*args) == ["supported", "refuted"]
    assert before == args


@pytest.mark.parametrize("damage", ["identity", "line", "other_call", "count", "timing"])
def test_mismatched_archived_reference_cannot_pass(damage):
    rows, pos, ref, cid = _inputs()
    if damage == "line":
        ref["first_500_line"] = None
    if damage == "identity":
        cid = rows[0]["tool_calls"][0]["id"]
    if damage == "timing":
        pos["visible_from"] += 1
    if damage == "count":
        ref["completions"] = True
    if damage == "other_call":
        pos["issued"] = 1
    with pytest.raises(ValueError):
        trial._probe(rows, pos, ref, cid)


def test_unknown_or_unframed_reference_cannot_supply_a_status():
    with pytest.raises(ValueError):
        trial._reference(json.dumps(pair()[1]), "private")


def test_archived_example_is_bound_to_a_specific_completion_even_when_not_the_first_500():
    _, body = _page(*pair("private-first"), *pair("private-second"))
    assert trial._reference(body, "private", witness=4)["witness_500_line"] == 4
    for n in (0, 1, 3, 5, True):
        with pytest.raises(ValueError):
            trial._reference(body, "private", witness=n)
    _, other = _page(*pair("private-first"), pair("private-other", **{CODE: 200})[1])
    with pytest.raises(ValueError):
        trial._reference(other, "private", witness=3)
