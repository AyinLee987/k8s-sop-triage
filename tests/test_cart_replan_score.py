"""Synthetic pages only. A correct guess cannot substitute for a selected page and a valid witness."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_rpc_rejection import CONVERT, QUOTE
from test_cart_rpc_review import example
from test_service_projection_guards import base

from scripts.cart_replan_score import best_visible, score

SHIP = "shippingservice"
FX = "currencyservice"
PAIR = {"rpc": "shippingservice.GetQuote", "code": "Unavailable", "page": "open", "error": 1, "completion": 2}
FULL = {**PAIR, "service": SHIP, "app": "paymentservice"}
UNKNOWN = {"unknown": True}


def _capture(action, tool, params, body):
    args = json.dumps(params)
    meta = json.dumps({"tool_name": tool, "tool_call_id": action})
    text = f"Params used for the tool call: {args}. The tool call output follows on the next line.\n"
    return {
        "request": {"id": action, "function": {"name": tool, "arguments": args}},
        "reply": {
            "role": "tool",
            "tool_call_id": action,
            "name": tool,
            "content": text + "tool_call_metadata=" + meta + body,
        },
    }


def _logs(action, *rows):
    return _capture(action, "fetch_pod_logs", *_page(*rows))


def _service(name, app, *, returned=None):
    params, data = base()
    data["results"] = [{"name": returned or name, "selector": {"app": app}}]
    return _capture(name, "kubernetes_jq_query", params, json.dumps(data))


@pytest.fixture
def tape():
    a, b = (example(QUOTE, key) for key in ("a", "b"))
    return {
        "source": "quote",
        "pages": {
            "entry": _logs("entry", a[1], b[1]),
            "open": _logs("open", *a, *b),
            "narrow": _logs("narrow", *a),
            SHIP: _service(SHIP, "paymentservice"),
            FX: _service(FX, FX),
        },
    }


@pytest.mark.parametrize("path", [("open", SHIP), (SHIP, "open")])
def test_every_witness_can_support_a_complete_or_partial_answer_in_either_order(tape, path):
    before = deepcopy(tape)
    assert best_visible(tape["pages"], path) == FULL
    assert score(tape, path, FULL) == "complete"
    assert score(tape, path, {**FULL, "error": 3, "completion": 4}) == "complete"
    assert score(tape, path, PAIR) == "partial"
    assert score(tape, path, UNKNOWN) == "miss"
    assert tape == before


def test_two_log_queries_can_cite_either_page_but_cannot_supply_a_selector(tape):
    path = ("narrow", "open")
    assert best_visible(tape["pages"], path) == {**PAIR, "page": "narrow"}
    assert score(tape, path, PAIR) == "partial"
    assert score(tape, path, {**PAIR, "page": "narrow", "error": 3, "completion": 4}) == "unsupported"
    assert score(tape, path, FULL) == "unsupported"


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        {},
        {"unknown": 1},
        {"unknown": False},
        {**PAIR, **UNKNOWN},
        {**PAIR, "service": SHIP},
        {**FULL, "app": SHIP},
        {**FULL, "service": FX},
        {**PAIR, "error": True},
        {**PAIR, "completion": 2.0},
        {**PAIR, "error": "1"},
        {**PAIR, "completion": 4},
        {**PAIR, "page": "entry"},
        {**PAIR, "page": "narrow"},
        {**PAIR, "code": "Unknown"},
        {**PAIR, "rpc": "currencyservice.Convert"},
        {**FULL, "root_cause": "selector"},
    ],
)
def test_no_credit_for_unseen_or_inconsistent_claims_or_ambiguous_types(tape, answer):
    assert score(tape, ("open", SHIP), answer) == "unsupported"


@pytest.mark.parametrize("path", [("entry",), ("open", "open"), ("open", SHIP, FX), ("other",), ("open", [])])
def test_paths_are_bounded_and_unique_even_for_unknown(tape, path):
    assert score(tape, path, UNKNOWN) == "unsupported"
    with pytest.raises(ValueError, match="invalid cart"):
        best_visible(tape["pages"], path)


def test_the_right_service_is_selected_by_the_innermost_failure_not_the_outer_message(tape):
    tape["source"] = "convert"
    tape["pages"]["open"] = _logs("open", *example(CONVERT, "a"))
    pair = {**PAIR, "rpc": "currencyservice.Convert"}
    full = {**pair, "service": FX, "app": FX}
    assert best_visible(tape["pages"], ("open", SHIP)) == pair
    assert score(tape, ("open", SHIP), {**FULL, **pair}) == "unsupported"
    assert best_visible(tape["pages"], ("open", FX)) == full
    assert score(tape, ("open", FX), full) == "complete"
    assert score(tape, ("open", SHIP), full) == "unsupported"


@pytest.mark.parametrize("damage", ["name", "status", "id"])
def test_selector_requires_successful_correctly_bound_service_result(tape, damage):
    if damage == "name":
        tape["pages"][SHIP] = _service(SHIP, "paymentservice", returned=FX)
    elif damage == "status":
        tape["pages"][SHIP]["reply"]["status"] = "error"
    else:
        tape["pages"][SHIP]["reply"]["tool_call_id"] = FX
    assert score(tape, ("open", SHIP), FULL) == "unsupported"


@pytest.mark.parametrize("case", ["probes", "conflict"])
def test_unknown_depends_on_world_but_the_visible_decision_does_not(tape, case):
    assert best_visible({"entry": tape["pages"]["entry"]}, ()) == UNKNOWN
    assert score(tape, (), UNKNOWN) == "miss"
    error, done = example(QUOTE, "a")
    hidden = {"message": "probe"} if case == "probes" else {**error, "session": "conflict"}
    tape["pages"]["open"] = _logs("open", hidden, done)
    tape["source"] = case
    assert best_visible(tape["pages"], ("open", SHIP)) == UNKNOWN
    assert score(tape, ("open", SHIP), UNKNOWN) == "abstain"
    assert score(tape, ("open", SHIP), FULL) == "unsupported"


def test_a_later_page_can_withdraw_a_previously_supported_citation(tape):
    _, done = example(QUOTE, "a")
    tape["pages"]["open"] = _logs("open", {**done, "session": "changed"})
    earlier = {**PAIR, "page": "narrow"}
    assert score(tape, ("narrow",), earlier) == "partial"
    assert score(tape, ("narrow", "open"), earlier) == "unsupported"
    assert best_visible(tape["pages"], ("narrow", "open")) == UNKNOWN


def test_error_and_completion_on_separate_pages_are_not_a_pair(tape):
    error, done = example(QUOTE, "a")
    tape["pages"]["open"] = _logs("open", error)
    tape["pages"]["narrow"] = _logs("narrow", "other", done)
    path = ("open", "narrow")
    assert best_visible(tape["pages"], path) == UNKNOWN
    assert score(tape, path, PAIR) == "unsupported"
