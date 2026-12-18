"""Test the live decision boundary with synthetic linked requests and replies."""

import json
from copy import deepcopy
from itertools import product
from unittest.mock import patch

import pytest
from test_cart_decision_link import _rows, _step, close_window, page, together
from test_cart_service_check import CART, CONVERT, QUOTE
from test_service_assist import _send, _stop
from test_service_decision import _batch, _pair

from scripts import service_pair_controls, service_window_dispatch
from triage import cart_recovery_assist as flow

_ROUTES = {CART: "cartservice", CONVERT: "currencyservice", QUOTE: "shippingservice"}
_CLOCK = "2026-01-02T14:04:00Z"


def _prefix(n=3):
    return together(close_window(*page(range(n))))


def _receipt(messages, batch, outcomes, *, clock=_CLOCK):
    (q,) = flow.cart_decision.preview(messages, budget=1).queries
    (req,) = batch["tool_calls"]
    assert req["function"]["name"] == "fetch_pod_logs"
    assert json.loads(req["function"]["arguments"]) == q.params
    args = q.params
    rows = []
    for i, outcome in enumerate(outcomes):
        bundle = _rows(i, outcome)
        if outcome in _ROUTES:
            bundle[1]["error"] = outcome
        rows.extend(bundle)
    _, reply = _step(q, 0, rows, clock=clock)
    reply["content"] = reply["content"].replace("next-0", req["id"])
    reply["tool_call_id"] = req["id"]
    messages.extend([batch, reply])
    issue, body = flow.tool_evidence.unpack(
        reply["content"], args, req["id"], "fetch_pod_logs", require_echo=True
    )
    assert not issue
    return [
        {
            "tool_call_id": req["id"],
            "tool_name": "fetch_pod_logs",
            "result": {"status": "success", "params": args, "data": body.strip()},
        }
    ]


def _trial(outcomes, *, mode="aligned", reverse=False, records=False, budget=3, prior=None):
    history = (prior or []) + _prefix(3 * len(outcomes))
    snapshot = deepcopy(history)
    calls = []

    def dispatch(batch):
        calls.append(deepcopy(batch))
        if len(calls) == 1:
            return _receipt(history, batch, outcomes)
        assert len(calls) == 2
        args = json.loads(batch["tool_calls"][0]["function"]["arguments"])
        name = (args["field_selector"] or args["label_selector"]).split("=")[1]
        if mode in ("slice_port", "service_target"):
            # These three services expose the same public and target numbers.
            # Use an actual change instead of assigning the existing value.
            data = service_window_dispatch._snapshot(name, mode)
            with patch.object(service_pair_controls, "_fixtures", return_value=data):
                return _send(history, batch, mode=mode, service=name, reverse=reverse, reverse_records=records)
        return _send(history, batch, mode=mode, service=name, reverse=reverse, reverse_records=records)

    result = flow.run(history, budget=budget, dispatch_batch=dispatch)
    assert history[: len(snapshot)] == snapshot
    assert result.offered == sum(len(b["tool_calls"]) for b in calls) <= budget
    assert all(
        x not in repr(result) for x in ("private-", "http.req.id", "jq_expr", "tool_call_id", "rpc error")
    )
    return result, calls, history


@pytest.mark.parametrize("reason,reverse,records", tuple(product(_ROUTES, [True, False], [True, False])))
@pytest.mark.parametrize(
    "mode,need,selector",
    [
        ("aligned", "matched", "matches"),
        ("selector", "matched", "different"),
        ("unknown_ready", "review_members", "matches"),
        ("service_target", "review_mapping", "matches"),
        ("second_page", "matched", "matches"),
        ("slice_port", "review_difference", "matches"),
    ],
)
def test_no_answer_key_controls_the_second_batch(reason, reverse, records, mode, need, selector):
    result, calls, history = _trial([reason], mode=mode, reverse=reverse, records=records)
    assert result.state == "checked" and result.offered == 3 and len(history) == 7
    assert result.counts == {"recovered": 1, "pending": 2, "unresolved": 0, "conflict": 0}
    assert result.service == _ROUTES[reason] and len(calls) == 2
    (pair,) = result.evidence
    assert (
        pair.original_call,
        pair.original_line,
        pair.lookup_call,
        pair.error_line,
        pair.completion_line,
    ) == (1, 1, 2, 2, 3)
    assert pair.rpc.split(".")[0] == result.service
    summary = result.check.summary
    assert (summary["need"], summary["selector"]) == (need, selector)
    assert summary["slice_basis"] == 4 and not summary["pending"]
    assert summary["evidence"]["service"][0]["issued"] == 3
    assert flow.run(history, budget=3, dispatch_batch=_stop).state == "idle"


@pytest.mark.parametrize(
    "outcomes,state",
    [
        (["conflict"], "conflict"),
        (["missing"], "unresolved"),
        (["duplicate"], "conflict"),
        ([QUOTE, "conflict"], "conflict"),
        ([QUOTE, "missing"], "partial"),
        ([QUOTE, CART], "ambiguous"),
        ([CART, CONVERT], "ambiguous"),
    ],
)
def test_ambiguous_missing_or_conflicted_page_cannot_select_one_receiver(outcomes, state):
    result, calls, _ = _trial(outcomes)
    assert result.state == state and result.service is result.check is None
    assert result.offered == len(calls) == 1


@pytest.mark.parametrize("budget", [0, 1, 2, 3])
def test_budget_applies_to_calls_not_batches(budget):
    out, _, _ = _trial([QUOTE, QUOTE], budget=budget)
    assert out.offered == budget
    if budget:
        assert out.counts["recovered"] == 2 and out.service == "shippingservice"
        assert out.check.offered == budget - 1
    else:
        assert out.state == "idle"


@pytest.mark.parametrize(
    "damage",
    [
        "append",
        "reply",
        "prefix",
        "receipt",
        "arguments",
        "pause",
        "images",
        "status",
        "clock",
        "duplicate",
        "raise",
        "wrong_id",
        "channel",
    ],
)
def test_no_activation_or_retry_after_uncertain_transport(damage):
    messages = _prefix()
    n = 0

    def send(batch):
        nonlocal n
        n += 1
        if damage == "raise":
            raise ValueError("private123")
        receipts = _receipt(
            messages, batch, [CART], clock="2026-01-02T14:02:01Z" if damage == "clock" else _CLOCK
        )
        row = receipts[0]
        if damage == "append":
            messages.pop()
        if damage == "reply":
            messages[-1]["content"] += "corruption"
        if damage == "prefix":
            messages[0]["content"] = "rewrite"
        if damage == "receipt":
            row["result"]["data"] += "altered"
        if damage == "arguments":
            row["result"]["params"]["limit"] = 9
        if damage == "pause":
            row["pending_approval"] = True
        if damage == "images":
            row["images"] = ["x"]
        if damage == "status":
            row["result"]["status"] = "error"
        if damage == "duplicate":
            receipts *= 2
        if damage == "wrong_id":
            row["tool_call_id"] = "other"
        if damage == "channel":
            row["result"]["content"] = "second"
        return receipts

    result = flow.run(messages, budget=3, dispatch_batch=send)
    assert result == flow.Result("uncertain", 1) and n == 1


@pytest.mark.parametrize("budget", [-1, True, False, None, 4, "2", 1.0])
def test_reject_invalid_budgets(budget):
    assert flow.run(_prefix(), budget=budget, dispatch_batch=_stop) == flow.Result("invalid")


def test_unbounded_or_invalid_windows_do_not_dispatch():
    assert flow.run(together(page(range(3))), budget=3, dispatch_batch=_stop) == flow.Result("invalid")
    assert flow.run(_prefix(), budget=3, dispatch_batch=_stop, since_turn=4) == flow.Result("invalid")
    assert flow.run(_prefix()[:1], budget=3, dispatch_batch=_stop) == flow.Result("invalid")


def test_prior_service_observation_is_not_repeated():
    result, batches, _ = _trial([CART], prior=_batch(_pair("service", service="cartservice", cid="cart-log-1")))
    assert result.state == "checked" and result.offered == 2
    assert batches[0]["tool_calls"][0]["id"] == "cart-log-2"
    assert result.check.summary["already_issued"] == ["service"]
    assert result.check.summary["selected"] == ["slice"]


def test_second_dispatch_exception_is_charged_in_full():
    history = _prefix()

    def send(batch):
        if len(history) == 2:
            return _receipt(history, batch, [CONVERT])
        raise RuntimeError("private dispatch error")

    result = flow.run(history, budget=3, dispatch_batch=send)
    assert result.offered == 3 and result.state == "uncertain" and result.check.offered == 2
    assert "private" not in repr(result)
