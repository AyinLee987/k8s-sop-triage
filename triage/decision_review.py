"""One local, read-only review of the next Holmes decision.

Input ends at the pending assistant message. Never return the message, edited
parameters, identifiers, model prose, or raw replies. No archive or grading input.
"""

from __future__ import annotations

from triage import (
    cart_claim,
    cart_gap_coach,
    decision_scope,
    dispatch_budget,
    dispatch_review,
    holmes_io,
    log_selection,
    quote_coach,
    tool_coach,
    tool_review_card,
)


def _issues(history, turn):
    result = []
    for entry, request, _ in tool_review_card._items(history):
        issue = tool_review_card._entry(entry.summary, request, shapes=False)
        dispatch_review._require(entry.summary["visible_from"] == turn)
        result.append({"issued": entry.summary["issued"], **issue})
    for advice in tool_coach.advise_table_filters(history):
        row = advice.summary
        dispatch_review._require(row["visible_from"] == turn and row["code"] == "literal_filter")
        result.append(
            {
                "issued": row["issued"],
                "tool": "table",
                "diagnostic": "literal_filter",
                "literal_label": row["literal_label"],
            }
        )
    return sorted(result, key=lambda item: item["issued"])


def _gap(history, turn):
    gap = cart_gap_coach.advise(history)
    if not gap:
        return None
    dispatch_review._require(gap["decision"] == turn)
    return {"count": len(gap["requests"]), "sources": gap["sources"], "advice": cart_gap_coach.describe(gap)}


def _candidate(messages):
    event = dispatch_budget.observe(messages)
    dispatch_review._require(event.state != "invalid")
    note = {"state": event.state}
    if event.state == "candidate":
        note.update(position=event.position, kind=event.kind, sibling_notices=event.sibling_notices)
    return note


def _unsigned_calls(calls):
    if calls is None:
        return True
    if type(calls) is not list:
        return False
    indexed = any("index" in req for req in calls)
    for i, req in enumerate(calls):
        if (
            type(req) is not dict
            or req.keys() - {"function", "type", "id", "index"}
            or type(req["function"]) is not dict
            or req["function"].keys() != {"arguments", "name"}
            or (indexed and (type(req.get("index")) is not int or req["index"] != i))
        ):
            return False
    return True


def _unsigned_message(current):
    if type(current) is not dict or current.get("role") != "assistant":
        return None
    if "token_count" in current:
        if type(current["token_count"]) is not int or current["token_count"] < 0:
            return None
        current = {k: v for k, v in current.items() if k != "token_count"}
    if (
        current.keys() - {"role", "content", "reasoning_content", "tool_calls", "provider_specific_fields"}
        or current.get("provider_specific_fields") not in (None, {"refusal": None})
        or not all(
            current.get(k) is None or type(current[k]) is str for k in ("content", "reasoning_content")
        )
        or not _unsigned_calls(current.get("tool_calls"))
        or not holmes_io._same_json(current, current)
    ):
        return None
    return current


def review(messages, *, address_states=False):
    """Use the complete uncompressed prefix and one fresh, unsigned assistant decision."""
    invalid = {"version": 1, "state": "invalid"}
    try:
        if not isinstance(messages, (tuple, list)) or not messages:
            return invalid
        history, current = list(messages[:-1]), messages[-1]
        current = _unsigned_message(current)
        if current is None:
            return invalid
        prefix = [*history, current]
        plan = dispatch_review.plan(prefix, static_checks=True, address_states=address_states)
        if plan.state not in ("ready", "empty"):
            return invalid
        answer = plan.state == "empty"
        if answer and not (current.get("content") or "").strip():
            return invalid
        note = {
            "version": 1,
            "state": "answer" if answer else "tools",
            "turn": plan.turn,
            "reply_issues": _issues(history, plan.turn),
            "cart_gap": _gap(history, plan.turn),
            "requests": plan.batch_size,
            "notices": plan.summary()["items"],
            "candidate": None if answer else _candidate(prefix),
            "cart_claim": cart_claim.review(history, current) if answer else None,
        }
        if address_states and not answer:
            candidate = note["candidate"]
            if candidate["state"] == "candidate":
                # A tentative quote fix can expose a readiness problem. Never
                # display that fix or count a new sibling warning as isolation.
                position = candidate["position"]
                if any(n["position"] == position and n["action"] == "verify" for n in note["notices"]):
                    note["candidate"] = {"state": "held"}
                else:
                    candidate["sibling_notices"] = sum(n["position"] != position for n in note["notices"])
        if not answer and (checks := log_selection._pending(prefix, plan)):
            note["exclusion_check"] = checks
            candidate = note["candidate"]
            if candidate["state"] == "candidate":
                candidate["sibling_notices"] += sum(c["position"] != candidate["position"] for c in checks)
        if route := quote_coach.decision(history):
            dispatch_review._require(route["decision"] == plan.turn)
            note["quote_check"] = route
        if (plan.turn == 1 or answer) and (issue := decision_scope.monitor_check(history)):
            note["monitor_check"] = issue
        if answer and (scope := decision_scope.review(history, current)):
            note["symptom_check"] = scope
        return note
    except dispatch_review._INVALID:
        return invalid
