"""Opt-in, single-batch Service checks at a completed Holmes tool boundary.

The caller owns dispatch, permission checks and the cumulative budget. No
client, cluster credentials, model or approval handler is installed here.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass

from triage import (
    coach_feedback,
    dispatch_review,
    holmes_io,
    query_arguments,
    query_review,
    service_decision,
    service_preview,
    tool_evidence,
)


@dataclass(frozen=True)
class Check:
    state: str
    offered: int = 0
    summary: dict | None = None


def _require(ok):
    if not ok:
        raise ValueError("inconsistent Service check")


def _closed(messages):
    # Reuse the pre-dispatch checks without adding a turn to the real history.
    _require(type(messages) is list and messages and messages[-1]["role"] == "tool")
    _, issued = dispatch_review._inventory([*messages, {"role": "assistant"}])
    requests = {q["id"]: q for q in service_decision._requests(messages)}
    for reply in messages:
        if reply["role"] != "tool":
            continue
        _require(reply.get("status", "success") in ("success", "error", "no_data"))
        req = requests[reply["tool_call_id"]]
        fn = req["function"]
        clean = reply
        if coach_feedback.marked(reply):
            clean, _ = coach_feedback._restore(req, reply, coach_feedback.ARGUMENT_MODE)
        problem, _ = tool_evidence.unpack(
            clean["content"], query_review._object(fn["arguments"]), req["id"], fn["name"]
        )
        _require(not problem)
    return set(issued)


def _batch(name, plan, used):
    calls = []
    serial = 0
    sides = plan.summary["selected"]
    _require(len(sides) == len(plan.queries) and len(set(sides)) == len(sides))
    for side, draft in zip(sides, plan.queries):
        kind = {"service": "services", "slice": "endpointslices"}[side]
        fixed = service_preview._request(name, kind)
        _require(holmes_io._same_json(draft, fixed))
        while True:
            serial += 1
            cid = f"service-check-{serial}"
            if cid not in used:
                break
        fn = {"name": fixed["name"], "arguments": json.dumps(fixed["arguments"], allow_nan=False)}
        calls.append({"type": "function", "id": cid, "function": fn})
    return {"role": "assistant", "tool_calls": calls}


def _verify(messages, before, batch, receipts):
    calls = batch["tool_calls"]
    start = len(before)
    _require(isinstance(receipts, (list, tuple)) and len(receipts) == len(calls))
    _require(holmes_io._same_json(messages[:start], before))
    extra = messages[start:]
    _require(len(extra) == 1 + len(calls) and holmes_io._same_json(extra[0], batch))
    _closed(messages)
    # Arrival and client-record order can differ from one another and from issue order.
    records = {r["tool_call_id"]: r for r in receipts}
    requests = {q["id"]: q for q in calls}
    _require(requests.keys() == records.keys())
    for reply in extra[1:]:
        cid = reply["tool_call_id"]
        row, req = records.pop(cid), requests[cid]
        _require(all(dispatch_review._PAUSED.isdisjoint(part) for part in (row, row["result"])))
        _require(all(part.get("content") in (None, "") for part in (row, row["result"])))
        _require(query_arguments.receipt_consistent(row, req, reply))
        _require(coach_feedback.bound(req, reply, row))
    _require(not records)
    return extra


def run(messages, service, *, budget, dispatch_batch, since_turn=None, stable_snapshot=False):
    """After a complete batch, send at most one additional assistant message.

    dispatch_batch(batch) must append that exact message and its actual tool
    replies to messages, returning only this batch's client receipts. It is a
    trusted synchronous callback, invoked at most once. Keep the full history.
    stable_snapshot is only for reads guaranteed to use the same immutable objects.
    On 'uncertain' stop and reconcile the dispatcher before any further action.
    'offered' counts requests handed to the callback, even if delivery failed.
    """
    try:
        used = _closed(messages)
        before = deepcopy(messages)
        _require(holmes_io._same_json(before, messages))
        plan = service_decision.preview(
            before, service, budget=budget, since_turn=since_turn, stable_snapshot=stable_snapshot
        )
        _require(plan and len(plan.queries) <= budget)
        if not plan.queries:
            return Check("idle", summary=plan.summary)
        batch = _batch(service, plan, used)
        _require(callable(dispatch_batch))
    except dispatch_review._INVALID:
        return Check("invalid")
    offered = len(plan.queries)
    try:
        receipts = dispatch_batch(deepcopy(batch))
        extra = _verify(messages, before, batch, receipts)
        result = service_decision.link(
            before, service, extra, budget=budget, since_turn=since_turn, stable_snapshot=stable_snapshot
        )
        _require(result and not result["pending"])
        for side in plan.summary["selected"]:
            _require(result["evidence"][side] and result["evidence"][side][-1]["issued"] > len(used))
    except Exception:  # noqa: BLE001 - transport may have sent any subset. Never automatically resend.
        return Check("uncertain", offered)
    return Check("checked", offered, result)
