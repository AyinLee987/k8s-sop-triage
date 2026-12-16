"""Only a verified tool reply may receive one fixed, page-local cart hint."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE, _pair
from test_log_funnel import POD
from test_visible_failures import CODE, REQ, STAMP

CALL_ID = "private-cart-call-9271"
ALT = "private-request-8132"


def _input(*rows, omitted=0):
    page = _page(*rows, omitted=omitted)
    message = _raw(page)["messages"][1]
    message["tool_call_id"] = CALL_ID
    message["content"] = message["content"].replace('"tool_call_id": "0"', f'"tool_call_id": "{CALL_ID}"')
    return page[0], message


def _suggest(params, message):
    from triage import cart_feedback

    before = deepcopy((params, message))
    result = cart_feedback.suggest(params, message)
    assert before == (params, message)
    if result is not None:
        assert isinstance(result, tuple)
        kind, hint = result
        assert isinstance(hint, str) and hint.strip() and hint.splitlines() == [hint]
        for private in (PRIVATE, ALT, CALL_ID, STAMP, POD, "private-browser", "rpc error:", "tool_call_id"):
            assert private not in hint
        if kind == "mixed":
            for name in ("shippingservice", "currencyservice", "cartservice", "GetQuote", "GetCart", "Convert"):
                assert name.lower() not in hint.lower()
    return result


def _other(rows):
    return [{**row, REQ: ALT, "session": "private-browser-two"} for row in rows]


@pytest.mark.parametrize(
    "reason,expected",
    [
        (QUOTE, "quote"),
        (QUOTE + ": " + CONVERT, "quote"),
        (CONVERT, "convert"),
        (CART, "cart"),
        (PRIVATE, "unknown"),
        (None, "unpaired"),
    ],
)
def test_fixed_text_independent_of_request_values_counts_and_line_numbers(reason, expected):
    error, done = _pair(reason)
    rows = [done] if reason is None else [error, done]
    first = _suggest(*_input(*rows))
    assert first and first[0] == expected
    params, message = _input("other line", *_other(rows), *rows, omitted=17)
    message.update(status="success", return_code=0)
    assert _suggest(params, message) == first


@pytest.mark.parametrize("reason", [CART, CONVERT, None])
def test_conflicting_or_partial_evidence_does_not_select_the_first_caller(reason):
    quote = _pair()
    other = _other(_pair(reason))
    if reason is None:
        other = other[1:]
    forward = _suggest(*_input(*quote, *other))
    assert forward and forward[0] == "mixed"
    assert _suggest(*_input(*other, *quote)) == forward


@pytest.mark.parametrize(
    "change",
    [
        {"role": "assistant"},
        {"name": "kubernetes_jq_query"},
        {"name": None},
        {"tool_call_id": "another-call"},
        {"status": "error"},
        {"status": "no_data"},
        {"error": PRIVATE},
        {"return_code": False},
        {"return_code": 1},
    ],
)
def test_non_tool_replies_and_explicit_failures_cannot_receive_feedback(change):
    params, message = _input(*_pair())
    assert _suggest(params, {**message, **change}) is None


@pytest.mark.parametrize("damage", ["empty_id", "no_echo", "other_limit", "clipped", "bare", "no_footer"])
def test_only_a_complete_reply_bound_to_the_parameters_can_trigger(damage):
    params, message = _input(*_pair())
    text = message["content"]
    if damage == "empty_id":
        message["tool_call_id"] = ""
        text = text.replace(CALL_ID, "")
    elif damage == "no_echo":
        text = text.split("\n", 1)[1]
    elif damage == "other_limit":
        params["limit"] += 1
    elif damage == "clipped":
        text = text[:-12]
    elif damage == "bare":
        text = _page(*_pair())[1]
    elif damage == "no_footer":
        text = text.split("=" * 80, 1)[0]
    assert _suggest(params, {**message, "content": text}) is None


@pytest.mark.parametrize("key", ["cart_rpc_hint", "endpoint_query_hint", "reserved"])
def test_never_stack_or_overwrite_metadata_even_if_a_hint_would_be_correct(key):
    params, message = _input(*_pair())
    _, hint = _suggest(params, message)
    marker = "tool_call_metadata={"
    assert message["content"].count(marker) == 1
    message["content"] = message["content"].replace(
        marker, marker + json.dumps(key) + ": " + json.dumps(hint) + ", "
    )
    assert _suggest(params, message) is None


def test_unrelated_page_and_conflicting_source_cannot_acquire_a_hint():
    error, done = _pair()
    assert _suggest(*_input({**done, CODE: 200})) is None
    assert _suggest(*_input("- Pod: unrelated", error, done)) is None
