"""Propose one extra output key on a self-corrected, unsent EndpointSlice read.

Keep the selector as a constraint only. A service identity must still be
projected and checked in each returned row. Never execute the proposal.
"""

from __future__ import annotations

from triage import (
    dispatch_draft,
    dispatch_review,
    endpoint_dispatch,
    endpoint_overlap,
    endpoint_retry,
    service_decision,
    service_preview,
    service_recovery,
    tool_coach,
)

_COLUMN = 'svc:.metadata.labels["kubernetes.io/service-name"]'


def _add(item):
    shape = item.shape
    if (
        item.params["kind"] != "endpointslices"
        or item.selection != ()
        or shape.wrapped
        or shape.port_key
        or shape.slice_access not in ("optional", "plain")
        or shape.slice_access == "optional"
        and shape.slice_fields != {"name": ".name", "protocol": ".protocol", "port": ".port"}
        or endpoint_dispatch._misleading_ready(shape)
        or len(shape.endpoint_fields or {}) != 2
        or any(k.lower() == "svc" for k in (*shape.fields, *shape.endpoint_fields))
    ):
        return None
    expr = item.params["jq_expr"]
    end = expr.rindex("}")
    revised = expr[:end] + "," + _COLUMN + expr[end:]
    try:
        after, filtered, label, _, _ = endpoint_overlap._member_plan(revised)
    except (ValueError, RecursionError):
        return None
    if (
        filtered
        or label != "svc"
        or after.wrapped
        or after.fields != {**shape.fields, "svc": ".metadata.labels[@]"}
        or after.endpoint_fields != shape.endpoint_fields
        or after.slice_fields != shape.slice_fields
    ):
        return None
    return {**item.params, "jq_expr": revised}


def _previous(messages, name, turn):
    history = messages[:-1]
    arrivals = tool_coach._arrivals(history)
    if len(arrivals) != 2:
        return False
    try:
        trigger = service_recovery._trigger(messages, name)
    except (TypeError, ValueError):
        return False
    fixed = service_preview._request(name, "services")
    if not any(
        pos["issued"] != trigger and service_decision._same(req, fixed, reserve=True)
        for pos, req, _ in arrivals
    ):
        return False
    plan = service_decision.preview(history, name, budget=0, since_turn=turn - 1)
    if not plan:
        return False
    state = plan.summary
    return (
        state["need"] == "slice"
        and state["selector"] == "matches"
        and state["mapping"] == "verified"
        and not state["pending"]
        and not state["unverified"]
        and len(state["evidence"]["service"]) == 1
        and not state["evidence"]["slice"]
    )


def prepare(messages):
    """Use only the immediately preceding Service plus specific error and one pending retry."""
    unchanged = dispatch_draft.Draft("unchanged")
    try:
        turn, issued = dispatch_review._inventory(messages)
        calls = messages[-1].get("tool_calls") or []
        if turn < 2 or len(calls) != 1 or messages[-2]["role"] != "tool":
            return unchanged
        req = calls[0]
        number = issued[req["id"]]
        name = service_recovery._target(req, {"issued": number, "turn": turn})
        if not name:
            return unchanged
        item = endpoint_retry._request(req, number, turn)
        proposed = _add(item)
        if not proposed or not _previous(messages, name, turn):
            return unchanged
        # The current evidence window can move. An earlier request still
        # reserves its projection, including equivalent whitespace or omitted nulls.
        _, _, keys, uncertain = endpoint_dispatch._inventory(messages, issued)
        if (
            uncertain
            or keys[endpoint_dispatch._key(item.params)] != 1
            or keys[endpoint_dispatch._key(proposed)]
        ):
            return dispatch_draft.Draft("held")
        review = dispatch_review.plan(messages, static_checks=True, address_states=True)
        if review.state != "ready" or review.items:
            return dispatch_draft.Draft("held")
        notice = dispatch_review.Notice({"position": 1, "category": "endpoint", "action": "preview"}, proposed)
        return dispatch_draft._build(messages, review, [notice], True, address_states=True)
    except dispatch_review._INVALID:
        return dispatch_draft.Draft("invalid")
