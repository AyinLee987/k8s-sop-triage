"""Use only caller-visible GET /cart pairs, then append a real-shaped synthetic tool batch."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE
from test_cart_rpc_review import example
from test_service_assist import _send, _stop
from test_service_decision import _batch, _pair
from test_visible_failures import CODE, REQ

from triage import cart_service_assist as assist

_PATHS = [(CART, "cartservice"), (QUOTE, "shippingservice"), (CONVERT, "currencyservice")]


def _parallel(*pages):
    source = messages(*pages)
    requests = [m["tool_calls"][0] for m in source if m["role"] == "assistant"]
    return [
        {"role": "assistant", "tool_calls": requests},
        *(m for m in reversed(source) if m["role"] == "tool"),
    ]


@pytest.mark.parametrize("reason,name", _PATHS)
@pytest.mark.parametrize("budget", (0, 1, 2))
@pytest.mark.parametrize("reverse", (True, False))
def test_first_pair_reaches_the_right_service_without_revealing_business_data(reason, name, budget, reverse):
    e, d = example(reason, "private-key")
    history = messages(_page(d), _page("other", e, d))
    prefix = deepcopy(history)
    batches = []

    def send(batch):
        batches.append(batch)
        return _send(history, batch, service=name, reverse=reverse)

    result = assist.run(history, budget=budget, dispatch_batch=send)
    assert result.route == assist.Route("selected", name, (assist.Witness(2, 2, 3),))
    assert result.check.state == ("checked" if budget else "idle")
    assert result.check.offered == budget and len(batches) == int(bool(budget))
    assert result.check.summary["need"] == ("both", "slice", "matched")[budget]
    assert history[: len(prefix)] == prefix
    for key in (PRIVATE, "private-key", "jq_expr", "http.req", "tool_call_id", "rpc error:", "192.0.2."):
        assert key not in repr(result)
    if budget:
        assert assist.run(history, budget=2, dispatch_batch=_stop).route.state == "no_pair"


@pytest.mark.parametrize("reason,name", _PATHS)
def test_one_witness_per_distinct_request_in_issuance_order(reason, name):
    a, b = example(reason, "one"), example(reason, "two")
    history = _parallel(_page(*a), _page(*b, *a))
    result = assist.run(history, budget=0, dispatch_batch=_stop)
    assert result.route == assist.Route("selected", name, (assist.Witness(1, 1, 2), assist.Witness(2, 1, 2)))


@pytest.mark.parametrize("reason,name", _PATHS)
def test_prior_pair_suppresses_repeated_request_not_new_evidence(reason, name):
    a, b = example(reason, "one"), example(reason, "two")
    result = assist.run(messages(_page(*a), _page(*a)), budget=2, since_turn=2, dispatch_batch=_stop)
    assert result.route == assist.Route("repeat") and result.check is None
    fresh = messages(_page(*a), _page(*a, *b))
    assert assist.select(fresh) == assist.Route("selected", name, (assist.Witness(2, 3, 4),))


@pytest.mark.parametrize("scenario", ("on_page", "parallel", "earlier_repeat"))
def test_do_not_arbitrarily_rank_multiple_services(scenario):
    a, b = example(QUOTE, "one"), example(CONVERT, "two")
    history = {
        "on_page": messages(_page(*a, *b)),
        "parallel": _parallel(_page(*a), _page(*b)),
        "earlier_repeat": messages(_page(*a), _page(*a, *b)),
    }[scenario]
    result = assist.run(history, budget=2, dispatch_batch=_stop)
    assert result.route == assist.Route("ambiguous") and result.check is None


@pytest.mark.parametrize(
    "case",
    (
        "earlier",
        "cross_page",
        "reversed",
        "missing",
        "private",
        "success",
        "conflict",
        "distinct",
        "late",
        "stale",
        "header",
        "pending",
        "pending_other",
        "empty",
        "assistant",
    ),
)
def test_no_response_to_ambiguous_incomplete_or_noncurrent_input(case):
    e, d = example(QUOTE, "one")
    source = messages(_page(e, d))
    history = {
        "earlier": messages(_page(e, d), _page("unrelated")),
        "cross_page": messages(_page(e), _page(d)),
        "reversed": messages(_page(d, e)),
        "missing": messages(_page(d)),
        "private": messages(_page({**e, "error": "shippingservice.GetQuote"}, d)),
        "success": messages(_page(e, {**d, CODE: 200})),
        "conflict": messages(_page({**d, CODE: 200}), _page(e, d)),
        "distinct": messages(_page(e, {**d, REQ: "different"})),
        "late": [source[0], {"role": "assistant", "content": "wait"}, source[1]],
        "stale": source,
        "header": [source[0], {**source[1], "tool_call_id": "different"}],
        "pending": [source[0], {**source[1], "status": "pending_approval"}],
        "pending_other": _parallel(_page(e, d), _page(e, d))[:-1],
        "empty": [],
        "assistant": [*source, {"role": "assistant", "content": "shippingservice"}],
    }[case]
    result = assist.run(
        history, budget=2, since_turn=2 if case in ("stale", "conflict") else None, dispatch_batch=_stop
    )
    assert result.route.state in ("invalid", "no_pair") and result.check is None


@pytest.mark.parametrize("boundary", (True, False, 0, -1, 2, [], 1.0, "1"))
def test_only_visible_turns_can_trigger_a_route(boundary):
    history = messages(_page(*example(CART, "one")))
    assert assist.select(history, since_turn=boundary) == assist.Route("invalid")


@pytest.mark.parametrize("reason,name", _PATHS)
def test_existing_evidence_waives_one_service_read(reason, name):
    history = _batch(_pair("service", service=name)) + messages(_page(*example(reason, "one")))

    def send(batch):
        assert json.loads(batch["tool_calls"][0]["function"]["arguments"])["kind"] == "endpointslices"
        return _send(history, batch, service=name)

    result = assist.run(history, budget=1, dispatch_batch=send)
    assert result.check.state == "checked" and result.check.summary["need"] == "matched"


def test_prior_block_and_transport_failure_stay_visible():
    history = _batch(_pair("service", service="cartservice"), _pair("slice", service="cartservice"))
    history += messages(_page(*example(CART, "one")))
    result = assist.run(history, budget=2, since_turn=2, dispatch_batch=_stop)
    assert result.check.summary["window"]["blocked_by_prior"] == ["service", "slice"]

    def fail(_):
        raise TimeoutError("private")

    broken = assist.run(messages(_page(*example(CART, "one"))), budget=2, dispatch_batch=fail)
    assert broken.check == assist.service_assist.Check("uncertain", 2)
