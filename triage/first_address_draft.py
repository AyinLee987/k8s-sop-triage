"""Optional private edits for a caller-bound discovery/v1 fixture before its first slice read.

Never infer a live tool's API binding from an expression or a future reply.
There is no dispatch here. Other ordinary previews still use the default policy.
"""

from __future__ import annotations

import re

from triage import (
    dispatch_draft,
    dispatch_review,
    endpoint_dispatch,
    endpoint_query,
    endpoint_repair,
    endpoint_retry,
    query_review,
)

# A prior alias, unknown resource or ambiguous request could be a slice read.
_OTHER = {"pods", "services", "deployments", "replicasets", "events", "nodes", "configmaps"}


def _first(messages, issued, number):
    requests, _, _, uncertain = endpoint_dispatch._inventory(messages, issued)
    if uncertain or requests.keys() != {number}:
        return None
    for msg in messages:
        for req in msg.get("tool_calls") or ():
            if issued[req["id"]] == number:
                continue
            fn = req["function"]
            if not fn["name"].startswith("kubernetes_"):
                continue
            kind = query_review.TOOLS.get(fn["name"])
            params = query_review._object(fn["arguments"])
            if not kind or not query_review._valid_query(kind, params) or params["kind"] not in _OTHER:
                return None
    return requests[number]


def _member_expression(action):
    """Exchange one top-level address alias for a per-endpoint array, only by opt-in."""
    before = action.shape
    if (
        before.endpoint_key
        or before.port_access
        or before.length_key
        or before.slice_access == "required"
        or any(k.lower() == "members" for k in before.fields)
        or (before.address_key and before.address_index)
    ):
        return None
    keys = [k for k in before.fields if k.lower() == "ready"]
    if len(keys) != 1:
        return None
    key = keys[0]
    match = re.fullmatch(r"\[(\.endpoints\[\]\??)(\.addresses\[\]\??)(?:\.ip)?\]", before.fields[key])
    if not match:
        return None
    value = "[" + match[1] + "|{addresses:[" + match[2] + "],ready:.conditions.ready}]"
    original = action.params["jq_expr"]
    try:
        # Locate the alias in the constructor, not a label or predicate literal.
        mask = endpoint_query._LITERAL.sub(lambda m: "X" * len(m[0]), original)
        start, end, short = endpoint_repair._member(mask, mask.index("{"), key)
        name = re.search(r"[{,]\s*(?P<key>" + re.escape(key) + r")\s*:\s*\Z", mask[:start])
        if short or not name or endpoint_query._compact(original[start:end]) != before.fields[key]:
            return None
        revised = original[: name.start("key")] + "members:" + value + original[end:]
        after = endpoint_query._projection(revised)
        expected = {k: v for k, v in before.fields.items() if k != key}
        if (
            after.wrapped != before.wrapped
            or endpoint_retry._selection(revised) != action.selection
            or after.fields != {**expected, "members": value}
            or after.endpoint_fields != {"addresses": "[" + match[2] + "]", "ready": ".conditions.ready"}
            or endpoint_dispatch._misleading_ready(after)
        ):
            return None
        return revised
    except (ValueError, RecursionError):
        return None


def _candidate(messages, review, *, ready_members=False):
    risks = [
        item.summary
        for item in review.items
        if (item.summary["category"] == "query_static" and item.summary["reason"] == "address_index")
        or (ready_members and item.summary["reason"] == "readiness_not_filtered")
    ]
    if len(risks) != 1:
        return None
    row = risks[0]
    _, issued = dispatch_review._inventory(messages)
    entry = _first(messages, issued, row["issued"])
    if not entry or not entry.shape or not (entry.shape.address_index or ready_members):
        return None
    params = entry.params
    if (
        params["namespace"] != "boutique"
        or params["kind"] != endpoint_retry._RESOURCE
        or any(params.get(k) is not None for k in ("label_selector", "field_selector"))
        or entry.shape.port_access
        or entry.shape.length_key
        or entry.selection is None
        or (entry.selection and "test(" in entry.selection[0])
    ):
        return None
    # Never silently substitute a change in layout for the three-byte deletion.
    if ready_members:
        expression = _member_expression(entry)
    else:
        expression = endpoint_dispatch._address_edit(entry)
    if expression is None:
        return None
    return dispatch_review.Notice(
        {"position": row["position"], "category": "endpoint", "action": "preview"},
        {**params, "jq_expr": expression},
    )


def prepare(messages, *, api_version):
    """Default previews plus one narrowly scoped first-read edit in the same private copy."""
    if type(api_version) is not str or api_version != endpoint_retry._VERSION:
        return dispatch_draft.Draft("invalid")
    review = dispatch_review.plan(messages, static_checks=True)
    if review.state == "invalid":
        return dispatch_draft.Draft("invalid")
    try:
        previews = [item for item in review.items if item.params is not None]
        if extra := _candidate(messages, review):
            previews.append(extra)
            previews.sort(key=lambda item: item.summary["position"])
        if not previews:
            return dispatch_draft.Draft("unchanged")
        return dispatch_draft._build(messages, review, previews, True)
    except dispatch_review._INVALID:
        return dispatch_draft.Draft("held")


def prepare_members(messages, *, api_version):
    """Opt in only to replacing a flat ready array with an array of member records."""
    if type(api_version) is not str or api_version != endpoint_retry._VERSION:
        return dispatch_draft.Draft("invalid")
    review = dispatch_review.plan(messages, address_states=True)
    if review.state == "invalid":
        return dispatch_draft.Draft("invalid")
    try:
        extra = _candidate(messages, review, ready_members=True)
        if not extra:
            return dispatch_draft.Draft("unchanged")
        return dispatch_draft._build(messages, review, [extra], True, address_states=True)
    except dispatch_review._INVALID:
        return dispatch_draft.Draft("held")
