"""Opt-in recovery of a cart log gap followed by at most one Service comparison.

The trusted host handles authorization, dispatch and cumulative accounting.
There are no model calls, tool clients, retries or background work here.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass

from triage import (
    cart_decision,
    cart_decision_review,
    cart_hint_recovery,
    cart_request_review,
    cart_service_assist,
    cart_service_check,
    dispatch_review,
    holmes_io,
    log_retry,
    query_review,
    service_assist,
    tool_coach,
    tool_evidence,
)

_require = service_assist._require


@dataclass(frozen=True)
class Evidence:
    original_call: int
    original_line: int
    lookup_call: int
    error_line: int
    completion_line: int
    rpc: str


@dataclass(frozen=True)
class Comparison:
    """Can this recovery report a comparison from its own configuration batch?

    matches is only about selector, port mapping and observed ready members.
    Even a fresh pair does not establish an atomic snapshot or service health.
    """

    basis: str
    service_calls: tuple[int, ...] = ()
    slice_calls: tuple[int, ...] = ()
    matches: bool | None = None


@dataclass(frozen=True)
class Result:
    state: str
    offered: int = 0
    counts: dict | None = None
    service: str | None = None
    check: service_assist.Check | None = None
    evidence: tuple[Evidence, ...] = ()

    @property
    def comparison(self) -> Comparison:
        """Separate historical observations from a fresh, two-sided comparison."""
        if not self.check or not self.check.summary or not self.evidence:
            return Comparison("unavailable")
        summary = self.check.summary
        services, slices = (summary["evidence"][side] for side in ("service", "slice"))
        calls, endpoints = (tuple(r["issued"] for r in rows) for rows in (services, slices))
        if not calls or not endpoints:
            return Comparison("incomplete", calls, endpoints)
        last = max(w.lookup_call for w in self.evidence)
        if max(*calls, *endpoints) <= last:
            return Comparison("prior", calls, endpoints)
        if (
            len(calls) != 1
            or len(endpoints) != 1
            or min(*calls, *endpoints) <= last
            or services[0]["turn"] != slices[0]["turn"]
        ):
            return Comparison("mixed", calls, endpoints)
        if (
            self.check.state != "checked"
            or self.check.offered != 2
            or summary["slice_basis"] != endpoints[0]
            or summary["unverified"]
            or summary["pending"]
            or summary["need"] == "conflict"
        ):
            return Comparison("review", calls, endpoints)
        match = None
        if (
            summary["selector"] == "different"
            or summary["mapping"] == "different"
            or summary["need"] == "review_difference"
        ):
            match = False
        elif (
            summary["selector"] == "matches"
            and summary["mapping"] == "verified"
            and summary["need"] == "matched"
            and summary["target_ready"]
        ):
            match = True
        return Comparison("same_batch", calls, endpoints, match)


def _log_batch(before, used, draft):
    # Never widen a moving time range. Keep the original Pod, namespace
    # and row limit. Only the generated ID/event selector may change.
    ((_, req, reply),) = [r for r in tool_coach._arrivals(before) if r[0]["issued"] == draft.issued]
    params, body, _, _ = cart_request_review._page(req, reply)
    _require(cart_hint_recovery._clock(params, body) is not None)
    _require(cart_decision._source_clocks(before, (draft,)) is not None)
    target = {**params, "filter": draft.params["filter"], "exclude_filter": None}
    _require(holmes_io._same_json(draft.params, target))
    for msg in before:
        for call in msg.get("tool_calls") or ():
            fn = call["function"]
            if fn["name"] == log_retry.TOOL and tool_evidence.parameters_match(
                log_retry.TOOL, query_review._object(fn["arguments"]), target
            ):
                return None
    serial = 1
    while f"cart-log-{serial}" in used:
        serial += 1
    fn = {"name": log_retry.TOOL, "arguments": json.dumps(target, allow_nan=False)}
    return {
        "role": "assistant",
        "tool_calls": [{"type": "function", "id": f"cart-log-{serial}", "function": fn}],
    }


def _verified(messages, before, batch, receipts):
    _require(type(receipts) in (list, tuple) and len(receipts) == 1)
    _require(holmes_io._same_json(messages[: len(before)], before))
    extra = messages[len(before) :]
    _require(len(extra) == 2 and holmes_io._same_json(extra[0], batch))
    service_assist._closed(messages)
    saved = receipts[0]
    _require(all(dispatch_review._PAUSED.isdisjoint(part) for part in (saved, saved["result"])))
    req = batch["tool_calls"][0]
    _require(cart_decision_review._confirmed(saved, req, extra[1]))
    args = query_review._object(req["function"]["arguments"])
    issue, _ = tool_evidence.unpack(extra[1]["content"], args, req["id"], log_retry.TOOL, require_echo=True)
    _require(not issue)
    linked = cart_decision.link(before, extra, budget=1)
    _require(linked is not None)
    return linked


def _route(messages, linked):
    if linked["conflict"]:
        return "conflict", None
    if not linked["recovered"]:
        return "unresolved", None
    if linked["unresolved"]:
        return "partial", None
    # The live page and the subset proved to repeat these original
    # completions must agree. Do not route from an unrelated new pair.
    pairs = [item["later"] for item in linked["recovered"]]
    services = {cart_service_check._SERVICES.get(ref["rpc"]) for ref in pairs}
    if None in services or len(services) != 1:
        return "ambiguous", None
    (name,) = services
    route = cart_service_assist.select(messages)
    positions = {(p["issued"], p["error_line"], p["completion_line"]) for p in pairs}
    if (
        route.state != "selected"
        or route.service != name
        or positions != {(r.issued, r.error_line, r.completion_line) for r in route.witnesses}
    ):
        return "unverified", None
    return "selected", name


@dataclass(frozen=True)
class Preview:
    """Numeric coverage of the first read only. No private query or authorization."""

    state: str
    targets: int = 0
    selected: int = 0
    pending: int = 0


def _prepare(messages, budget, since_turn):
    used = service_assist._closed(messages)
    _require(type(budget) is int and 0 <= budget <= 3)
    if since_turn is not None:
        _require(
            type(since_turn) is int and 1 <= since_turn <= 1 + sum(m["role"] == "assistant" for m in messages)
        )
    before = deepcopy(messages)
    _require(holmes_io._same_json(before, messages))
    plan = cart_decision.preview(before, budget=min(budget, 1))
    targets = plan.summary["targets"] if plan else 0
    if plan and plan.queries:
        (draft,) = plan.queries
        if batch := _log_batch(before, used, draft):
            n = len(draft.completion_lines)
            _require(0 < n == plan.summary["covered"] <= targets)
            return Preview("ready", targets, n, targets - n), before, batch
    return Preview("idle", targets, 0, targets), before, None


def preview(messages, *, budget, since_turn=None):
    """Dry-run the same validation as run. Never submit requests or retain parameters."""
    try:
        return _prepare(messages, budget, since_turn)[0]
    except cart_request_review._INVALID:
        return Preview("invalid")


def run(messages, *, budget, dispatch_batch, since_turn=None):
    """Spend up to three authorized calls: one log, then Service and/or EndpointSlice.

    dispatch_batch has the same synchronous append and receipt contract as
    service_assist.run. It may be called once per step. On uncertain, stop
    and reconcile with the host. Do not resubmit on the same prefix.
    Counts describe only the selected evidence. Pending targets remain unknown.
    """
    try:
        readiness, before, batch = _prepare(messages, budget, since_turn)
        if batch is None:
            return Result(readiness.state)
        _require(callable(dispatch_batch))
    except cart_request_review._INVALID:
        return Result("invalid")
    try:
        sent = dispatch_batch(deepcopy(batch))
        linked = _verified(messages, before, batch, sent)
        counts = {k: len(v) for k, v in linked.items()}
        state, name = _route(messages, linked)
        if name is None:
            return Result(state, 1, counts)
        evidence = tuple(
            Evidence(
                row["issued"],
                row["line"],
                row["later"]["issued"],
                row["later"]["error_line"],
                row["later"]["completion_line"],
                row["later"]["rpc"],
            )
            for row in linked["recovered"]
        )
    except Exception:  # noqa: BLE001 - the host may already have dispatched a request
        return Result("uncertain", 1)
    check = service_assist.run(
        messages, name, budget=budget - 1, dispatch_batch=dispatch_batch, since_turn=since_turn
    )
    return Result(
        check.state if check.state != "idle" else "selected", 1 + check.offered, counts, name, check, evidence
    )
