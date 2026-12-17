"""Offer one additive projection on the first broad slice read after verified cart failures.

Caller-side evidence chooses the comparison, never the query scope. Only a
private copy of an unsent batch is returned. This module executes nothing.
"""

from __future__ import annotations

from triage import (
    cart_request_review,
    cart_service_check,
    cart_slice_fields,
    dispatch_draft,
    dispatch_review,
    endpoint_dispatch,
    endpoint_overlap,
    endpoint_query,
    endpoint_retry,
    service_assist,
    service_decision,
)

_ALIAS = cart_slice_fields.ALIAS
_FIELDS = cart_slice_fields.FIELDS


def _target(history):
    view = cart_request_review.review(history)
    if not view:
        return None
    names = {
        cart_service_check._SERVICES[r["outcome"]]
        for r in view["requests"]
        if r["outcome"] in cart_service_check._SERVICES
    }
    if len(names) != 1:
        return None
    (name,) = names
    plan = service_decision.preview(history, name, budget=0)
    return name if plan and plan.summary["need"] in ("slice", "both") else None


def _add(params):
    if (
        params["namespace"] != "boutique"
        or params["field_selector"] is not None
        or params["label_selector"] is not None
        or params["kind"] != "endpointslices"
    ):
        return None
    expr = params["jq_expr"]
    try:
        shape, filtered, *original = endpoint_overlap._member_plan(expr)
        if (
            filtered
            or shape.slice_key
            or shape.port_access not in (None, "plain", "optional")
            or endpoint_dispatch._misleading_ready(shape)
            or any(key.lower() == _ALIAS.lower() for key in (*shape.fields, *shape.endpoint_fields))
        ):
            return None
        # Only insert a sibling field into the outer object. The supported
        # expression has no predicate and ends in } or }], plus whitespace.
        last = expr.rindex("}")
        revised = expr[:last] + "," + _ALIAS + ":" + _FIELDS + expr[last:]
        after, filtered, *bindings = endpoint_overlap._member_plan(revised)
        if (
            filtered
            or bindings != original
            or after.wrapped != shape.wrapped
            or after.endpoint_fields != shape.endpoint_fields
            or after.fields != {**shape.fields, _ALIAS: endpoint_query._compact(_FIELDS)}
            or after.slice_key != _ALIAS
            or after.slice_access != "guarded"
            or after.slice_fields != {"name": ".name", "protocol": ".protocol", "port": ".port"}
            or endpoint_retry._selection(expr) != endpoint_retry._selection(revised)
        ):
            return None
        return dict(params, jq_expr=revised)
    except (ValueError, RecursionError):
        return None


def _focus(params, proposed, name):
    original = params["jq_expr"]
    expr = cart_slice_fields.insert(original, name)
    restored, service = cart_slice_fields.split(expr)
    endpoint_query._require(service == name and restored == proposed["jq_expr"])
    shape, filtered, label, _, _ = endpoint_overlap._member_plan(expr)
    endpoint_query._require(not filtered and shape.port_service == name and shape.service_key == label)
    return dict(params, jq_expr=expr)


def prepare(messages, *, target_only=False):
    """Use only the completed history and final pending assistant batch.

    Preserve all earlier calls and siblings. A second slice request anywhere
    in the prefix, or an unresolved jq target, prevents this initial-read edit.
    """
    try:
        endpoint_query._require(type(target_only) is bool)
        turn, issued = dispatch_review._inventory(messages)
        history = messages[:-1]
        batch = messages[-1].get("tool_calls") or []
        unchanged = dispatch_draft.Draft("unchanged")
        if not batch or not history or history[-1].get("role") != "tool":
            return unchanged
        requests, _, _, uncertain = endpoint_dispatch._inventory(messages, issued)
        if uncertain or len(requests) != 1:
            return unchanged
        ((number, entry),) = requests.items()
        position = number - (len(issued) - len(batch))
        if position < 1 or not entry:
            return unchanged
        proposed = _add(entry.params)
        if not proposed:
            return unchanged
        service_assist._closed(history)
        name = _target(history)
        if not name:
            return unchanged
        if target_only:
            if len(entry.params["jq_expr"]) + len(cart_slice_fields.suffix(name)) > 4096:
                return unchanged
            proposed = _focus(entry.params, proposed, name)
        review = dispatch_review.plan(messages, static_checks=True)
        if (
            review.state != "ready"
            or review.turn != turn
            or any(item.summary["position"] == position for item in review.items)
        ):
            return dispatch_draft.Draft("held")
        notice = dispatch_review.Notice(
            {"position": position, "category": "endpoint", "action": "preview"}, proposed
        )
        return dispatch_draft._build(messages, review, [notice], True)
    except dispatch_review._INVALID:
        return dispatch_draft.Draft("invalid")
