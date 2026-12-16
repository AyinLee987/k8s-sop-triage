"""Describe actions after verified cart hints. A matching request does not prove causation."""

from __future__ import annotations

import json
from collections import defaultdict

from triage import (
    cart_exclusion_retry,
    cart_experiment,
    cart_feedback,
    cart_retry_evidence,
    grading_feedback,
    holmes_io,
    query_review,
    trajectory,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot verify cart hint history")


def _next(decisions, turn):
    if turn == len(decisions):
        return "final"
    calls = decisions[turn - 1].get("tool_calls") or []
    if any(call["function"]["name"] == cart_feedback.TOOL for call in calls):
        return "logs"
    return "tools" if calls else "other"


def _key(params):
    # Internal comparison only. Preserve types and ignore object key order.
    return json.dumps(params, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _match(row, before, attempts, offers):
    visible = row["visible_from"]
    if not attempts:
        return {"match": "no_exact_request"}
    if any(event["turn"] < visible for event, _ in attempts):
        return {"match": "issued_before_hint"}
    if len(attempts) != 1:
        return {"match": "ambiguous"}
    event, after = attempts[0]
    # A later hint cannot retroactively compete for an earlier request.
    if sum(turn <= event["turn"] for turn in offers) != 1:
        return {"match": "ambiguous"}
    retry = {
        "match": "next_turn" if event["turn"] == visible else "later",
        "retry_call": event["call"],
        "retry_turn": event["turn"],
        "retry_visible_from": event["visible_from"],
    }
    if event["status"] != "success":
        return {**retry, "outcome": "unverified"}
    evidence = cart_retry_evidence.compare(*before, *after)
    if evidence is None:
        return {**retry, "outcome": "incomparable"}
    return {**retry, "outcome": "compared", "evidence": evidence}


def _audit(data):
    _require(isinstance(data, dict) and not data.get("record_only") and not holmes_io.problem(data))
    assignment = grading_feedback.verified_assignment(data)
    _require(assignment.get(cart_experiment.MODE) == cart_feedback.MODE)
    count = assignment[cart_experiment.COUNT]
    messages = holmes_io.history(data)
    decisions = [m for m in messages if m["role"] == "assistant"]
    _require(all(m["role"] in ("system", "developer", "user", "assistant", "tool") for m in messages))
    _require(not any(m.get("tool_calls") for m in messages if m["role"] != "assistant"))
    if count == 0:
        return []

    # Join by call ID, never by storage order. The admission check has already
    # validated the complete history, archive, echoes, bodies and exact headers.
    events = trajectory.observation_events(data)
    _require(events)
    requests = {req["id"]: req for msg in decisions for req in msg.get("tool_calls") or []}
    tagged = {m["tool_call_id"] for m in messages if cart_experiment._has_hint(m)}
    attempts, offers = defaultdict(list), defaultdict(list)
    rows, pending = [], []
    for event in events:
        if event["tool"] != cart_feedback.TOOL:
            continue
        call = data["tool_calls"][event["call"] - 1]
        cid = call["tool_call_id"]
        params = query_review._object(requests[cid]["function"].get("arguments"))
        if params is None:
            _require(cid not in tagged)
            continue
        page = params, call["result"].get("data")
        attempts[_key(params)].append((event, page))
        if cid not in tagged:
            continue
        kind, _ = cart_feedback._choice(*page, retry=True)
        row = {k: event[k] for k in ("call", "turn", "visible_from")}
        row.update(kind=kind, next=_next(decisions, event["visible_from"]))
        rows.append(row)
        if kind == "ping":
            candidate = cart_exclusion_retry._candidate(*page)
            _require(candidate)
            target = _key(candidate)
            offers[target].append(event["visible_from"])
            pending.append((row, page, target))
    _require(len(rows) == count == len(tagged))
    for row, page, target in pending:
        row.update(_match(row, page, attempts[target], offers[target]))
    return sorted(rows, key=lambda r: (r["visible_from"], r["call"]))


def audit(data):
    """Return fixed categories and coordinates only. Never run, save or return a query."""
    try:
        return _audit(data)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError("cannot verify cart hint history") from None
