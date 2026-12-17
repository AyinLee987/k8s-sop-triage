"""Synthetic synchronous dispatch. No API, kubeconfig or model required."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_decision import _NAME, _SIDES, _batch, _page, _pair, _partial
from test_service_window import _alternate

from scripts import service_pair_controls as fixture
from triage import service_assist as assist


def _send(messages, batch, *, mode="aligned", service=_NAME, reverse=False, reverse_records=False):
    replies, receipts = [], []
    for req in batch["tool_calls"]:
        args = json.loads(req["function"]["arguments"])
        side = next(s for s, kind in _SIDES.items() if args["kind"] == kind)
        params, data = _page(side, mode, service=service)
        assert args == params
        _, reply, saved = _exchange(params, data, req["id"])
        replies.append(reply)
        receipts.append(saved)
    messages.extend([batch, *(reversed(replies) if reverse else replies)])
    return receipts[::-1] if reverse_records else receipts


def _stop(_):
    pytest.fail("unexpected dispatch")


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("reverse_records", [True, False])
@pytest.mark.parametrize("name,mode,need,count", tuple(fixture._matrix()))
def test_one_batch_with_independent_arrival_and_client_orders(
    name, mode, need, count, reverse, reverse_records
):
    messages = _batch(
        _pair("service", service="adservice" if name != "adservice" else "cartservice", cid="service-check-1")
    )
    frozen = deepcopy(messages)
    offered = []

    def send(batch):
        offered.append(batch)
        return _send(messages, batch, mode=mode, service=name, reverse=reverse, reverse_records=reverse_records)

    result = assist.run(messages, name, budget=2, since_turn=2, dispatch_batch=send)
    assert result.state == "checked" and result.offered == 2
    assert messages[:2] == frozen and len(messages) == 5 and offered == [messages[2]]
    assert [q["id"] for q in offered[0]["tool_calls"]] == ["service-check-2", "service-check-3"]
    assert (result.summary["need"], result.summary["target_ready"]) == (need, count)
    assert result.summary["slice_basis"] == 3 and result.summary["pending"] == []
    assert assist.run(messages, name, budget=2, since_turn=2, dispatch_batch=_stop).state == "idle"
    for secret in ("service-check-", "192.0.2.", "jq_expr", "boutique", name):
        assert secret not in repr(result)


@pytest.mark.parametrize("side", _SIDES)
def test_complete_only_missing_side_after_a_known_change(side):
    other = next(s for s in _SIDES if s != side)
    messages = _batch(_alternate("service"), _alternate("slice")) + _batch(_pair(other))
    prior = assist.run(messages, _NAME, budget=1, dispatch_batch=_stop)
    assert prior.state == "idle" and prior.summary["need"] == "matched"
    zero = assist.run(messages, _NAME, budget=0, since_turn=2, dispatch_batch=_stop)
    assert zero.offered == 0 and zero.summary["deferred"] == [side]
    changed = "public_port" if side == "slice" else "service_target"
    result = assist.run(
        messages,
        _NAME,
        budget=1,
        since_turn=2,
        dispatch_batch=lambda batch: _send(messages, batch, mode=changed),
    )
    assert result.state == "checked" and result.offered == 1
    assert result.summary["need"] == ("review_difference" if side == "slice" else "review_mapping")
    assert result.summary["evidence"][side] == [{"issued": 4, "turn": 3, "visible_from": 4}]
    assert result.summary["evidence"][other] == [{"issued": 3, "turn": 2, "visible_from": 3}]


def test_idle_can_mean_blocked_by_an_identical_request():
    messages = _batch(_pair("service"), _pair("slice"))
    result = assist.run(messages, _NAME, budget=2, since_turn=2, dispatch_batch=_stop)
    assert result.state == "idle" and result.summary["need"] == "both"
    assert result.summary["window"]["blocked_by_prior"] == list(_SIDES)


@pytest.mark.parametrize(
    "change",
    [
        "paused",
        "hidden",
        "reply",
        "extra",
        "bad_id",
        "unfinished",
        "foreign",
        "budget",
        "future",
        "missing",
        "closed",
        "backend",
    ],
)
def test_ineligible_prefix_never_dispatched(change):
    messages = _batch(_partial())
    if change == "paused":
        messages[0]["pending_approval"] = False
    if change == "hidden":
        messages[0]["tool_calls"][0]["function"]["approval_token"] = "private"
    if change == "reply":
        messages[1]["tool_name"] = "another"
    if change == "extra":
        messages[0]["function_call"] = {}
    if change == "bad_id":
        messages[1]["tool_call_id"] = "orphan"
    if change == "unfinished":
        messages = _batch(_partial(), _pair("slice"))[:-1]
    if change == "closed":
        messages.append({"role": "assistant", "content": "done"})
    if change == "missing":
        messages = []
    before = deepcopy(messages)
    result = assist.run(
        messages,
        "other" if change == "foreign" else _NAME,
        budget=True if change == "budget" else 2,
        since_turn=3 if change == "future" else 1,
        dispatch_batch=None if change == "backend" else _stop,
    )
    assert result == assist.Check("invalid") and messages == before


@pytest.mark.parametrize(
    "damage",
    [
        "before",
        "timeout",
        "after",
        "missing",
        "reply",
        "old",
        "choice",
        "reordered",
        "extra",
        "doubled",
        "mixed",
        "status",
        "client",
        "pause",
        "shadow",
        "identity",
        "params",
        "args",
        "tool",
        "role",
        "body",
        "both",
    ],
)
def test_transport_and_partial_failure_do_not_erase_history_or_trigger_a_second_batch(damage):
    messages = _batch(_partial())
    attempts = []

    def send(batch):
        attempts.append(1)
        if damage == "before":
            raise RuntimeError("private")
        records = _send(messages, batch)
        if damage == "timeout":
            messages.pop()
            raise TimeoutError("private")
        if damage == "after":
            raise ValueError("private")
        if damage == "missing":
            messages.pop()
        if damage == "reply":
            messages[-1]["content"] += " private"
        if damage == "old":
            messages[0]["content"] = "private"
        if damage == "choice":
            batch["tool_calls"][0]["function"]["arguments"] = "{}"
        if damage == "reordered":
            batch["tool_calls"].reverse()
        if damage == "extra":
            messages.append({"role": "user", "content": "private"})
        if damage == "doubled":
            records[0] = records[1]
        if damage == "mixed":
            records[0]["result"] = records[1]["result"]
        if damage == "status":
            records[0]["result"]["status"] = "error"
        if damage == "client":
            return None
        if damage == "pause":
            records[0]["pending_frontend"] = False
        if damage == "shadow":
            records[0]["function"] = {}
        if damage == "identity":
            records[0]["result"]["tool_call_id"] = "other"
        if damage == "params":
            records[0]["result"]["params"]["namespace"] = "private"
        if damage == "args":
            records[0]["arguments"] = "private"
        if damage == "tool":
            records[0]["tool_name"] = "other"
        if damage == "role":
            records[0]["role"] = "user"
        if damage == "body":
            records[0]["result"]["data"] += " "
        if damage == "both":
            data = records[0]["result"]
            old = data["data"]
            data["data"] = "{}"
            messages[-2]["content"] = messages[-2]["content"].replace(old, "{}")
        return records

    result = assist.run(messages, _NAME, budget=2, dispatch_batch=send)
    assert result == assist.Check("uncertain", 2)
    assert attempts == [1]
    assert len(messages) == (
        2 if damage == "before" else 4 if damage in ("missing", "timeout") else 6 if damage == "extra" else 5
    )


@pytest.mark.parametrize(
    "problem",
    (
        "pending_approval",
        "pending_frontend",
        "unknown",
        "empty",
        "missing",
        "number",
        "id",
        "name",
        "echo",
        "duplicate",
    ),
)
def test_require_settled_history_and_consistent_initial_header(problem):
    messages = _batch(_partial())
    reply = messages[1]
    if problem == "empty":
        reply["content"] = None
    elif problem == "missing":
        del reply["content"]
    elif problem == "number":
        reply["content"] = 1
    elif problem == "id":
        reply["content"] = reply["content"].replace('"partial"', '"unrelated"')
    elif problem == "name":
        reply["content"] = reply["content"].replace('"kubernetes_jq_query"', '"unrelated"')
    elif problem == "echo":
        reply["content"] = reply["content"].replace("boutique", "other", 1)
    elif problem == "duplicate":
        reply["content"] = reply["content"].replace('"partial"', '"partial", "tool_call_id":"partial"')
    else:
        reply["status"] = problem
    assert assist.run(messages, _NAME, budget=1, dispatch_batch=_stop) == assist.Check("invalid")


@pytest.mark.parametrize("nested", (True, False))
def test_receipt_cannot_supply_alternate_text(nested):
    messages = _batch(_pair("slice"))

    def send(batch):
        records = _send(messages, batch)
        part = records[0]["result"] if nested else records[0]
        part["content"] = "private"
        return records

    assert assist.run(messages, _NAME, budget=1, dispatch_batch=send) == assist.Check("uncertain", 1)
