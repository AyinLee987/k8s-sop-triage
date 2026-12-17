"""Optional private edits for a caller-bound discovery/v1 fixture before its first slice read.

Never infer a live tool's API binding from an expression or a future reply.
There is no dispatch here. Other ordinary previews still use the default policy.
"""

from __future__ import annotations

from triage import (
    dispatch_draft,
    dispatch_review,
    endpoint_dispatch,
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


def _candidate(messages, review):
    risks = [
        item.summary
        for item in review.items
        if item.summary["category"] == "query_static" and item.summary["reason"] == "address_index"
    ]
    if len(risks) != 1:
        return None
    row = risks[0]
    _, issued = dispatch_review._inventory(messages)
    entry = _first(messages, issued, row["issued"])
    if not entry or not entry.shape or not entry.shape.address_index:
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
    # This helper independently reparses the output, checks literal predicates,
    # forbids misleading ready labels, and admits exactly one three-byte removal.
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
