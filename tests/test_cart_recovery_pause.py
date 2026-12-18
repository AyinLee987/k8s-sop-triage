"""Pending actions are not completed approvals or tool evidence."""

import json
from copy import deepcopy

import pytest
from test_cart_recovery_assist import CART, _stop, _trial

from scripts import cart_recovery_pause as p


def _inputs(side):
    _, batches, _ = _trial([CART])
    label = p._LABELS[side]
    request = batches[0 if side == "log" else 1]
    (fn,) = [r["function"] for r in request["tool_calls"] if r["id"] == label]
    issued = [{"tool_call_id": label, "tool_name": fn["name"], "args_json": fn["arguments"]}]
    item = {"tool_call_id": label, "tool_name": fn["name"], "params": json.loads(fn["arguments"])}
    event = {"content": None, "pending_frontend_tool_calls": [], "pending_approvals": [item]}
    return event, label, issued, request


@pytest.mark.parametrize("side", p._LABELS)
def test_pause_is_bound_to_exact_original_arguments(side):
    data = _inputs(side)
    before = deepcopy(data)
    result = p._check_pause(*data)
    assert data == before
    flagged = [r["id"] for r in result["tool_calls"] if r.get("pending_approval")]
    assert flagged == [data[1]] and p._MARKER not in repr(data)


@pytest.mark.parametrize("side", p._LABELS)
@pytest.mark.parametrize("change", ["extra", "pending", "id", "name", "params", "arguments", "answer"])
def test_pause_cannot_be_reassigned_to_another_query(side, change):
    event, label, issued, request = _inputs(side)
    (entry,) = event["pending_approvals"]
    if change == "extra":
        event["pending_approvals"].append(deepcopy(entry))
    if change == "pending":
        event["pending_frontend_tool_calls"].append(deepcopy(entry))
    if change == "id":
        entry["tool_call_id"] = "unrelated"
    if change == "name":
        entry["tool_name"] = "different"
    if change == "params":
        entry["params"]["namespace"] = "different"
    if change == "arguments":
        issued[0]["args_json"] += " "
    if change == "answer":
        event["content"] = "premature"
    with pytest.raises(ValueError):
        p._check_pause(event, label, issued, request)


@pytest.mark.parametrize("side", p._LABELS)
def test_no_restart_even_with_one_action_complete(side):
    _, _, history = _trial([CART])
    pending = p._check_pause(*_inputs(side))
    if side == "log":
        messages = [*history[:2], pending]
    else:
        messages = [*history[:4], pending, history[6 if side == "service" else 5]]
    assert p.cart_recovery_assist.run(
        messages, budget=3, dispatch_batch=_stop
    ) == p.cart_recovery_assist.Result("invalid")
