"""Reconcile a frozen query warning with its own reply. Never execute an expression."""

from __future__ import annotations

from triage import (
    coach_feedback,
    endpoint_retry,
    endpoint_scope,
    jq_fallback,
    query_arguments,
    query_preflight,
    query_review,
    table_columns,
    turn_replay,
)

_CODE = {
    "jq_fallback": "jq_syntax",
    "address_index": "jq_index",
    "literal_field_selector": "selector",
    "selector_conflict": None,
    "replicaset_name_conflict": None,
    "service_columns": "columns",
    "service_label": "columns",
}
_RESOURCES = {
    "pods": "/v1",
    "services": "/v1",
    "deployments": "apps/v1",
    "endpointslices": "discovery.k8s.io/v1",
}


def _explicit_selector(params, body):
    # Only compare fixed literal cases, including the full selector pair and resource.
    # A generic BadRequest can also concern a label selector.
    version = _RESOURCES.get(params["kind"])
    label = params["label_selector"]
    if not version or label not in (None, "", "null") or params["field_selector"] != "null":
        return False
    resource = params["kind"]
    diagnostic = (
        f'Error from server (BadRequest): Unable to find "{version}, Resource={resource}" '
        f'that match label selector "{label or ""}", field selector "null": '
        "invalid selector: 'null'; can't understand 'null'"
    )
    return body["header"] is None and body["stderr"].removesuffix("\n").removesuffix("\r") == diagnostic


def assess(request, reply, client, *, issued, turn, reason):
    """Only a verified reply with the same scope and precise diagnostic may confirm the risk.

    Misbound inputs invalidate the comparison. An inconclusive but correctly
    attributed reply stays in the denominator. No arguments or output text leave here.
    """
    if reason not in _CODE or query_preflight.risk(request, issued, turn) != reason:
        raise ValueError("missing original query warning")
    if not coach_feedback.supports_hint(request, reply, client, mode=coach_feedback.ARGUMENT_MODE):
        raise ValueError("cannot bind query receipt")
    fn = request["function"]
    kind = query_review.TOOLS[fn["name"]]
    params = query_review._object(fn["arguments"])
    state, text = turn_replay.visible_body(params, reply, fn["name"])
    if state != "verified":
        raise ValueError("cannot bind visible query")
    data = query_review._object(text)
    if kind == "jq":
        if not query_arguments.receipt_consistent(client, request, reply):
            raise ValueError("cannot bind jq receipt")
        if not query_review._valid_query(kind, params):
            params = query_review.service_scope_params(params, data)
    category = query_review._classify(kind, params, data)
    if category in ("unknown", "other_stderr", "kind"):
        return "unverified"
    if reason == "replicaset_name_conflict":
        # An empty page cannot verify an object's absence. A nonempty one
        # contradicts the literal name constraints and cannot supply evidence.
        return "no_diagnostic" if category == "empty" else "unverified"
    if reason == "selector_conflict":
        # A vacuous selection needs no diagnostic. Even a successful empty
        # reply doesn't prove why it is empty or that a Service has no backends.
        entry = endpoint_retry._request(request, issued, turn)
        if not entry or not entry.shape:
            return "unverified"
        rows = data["results"]
        if category == "empty" or (
            category == "nonempty" and entry.shape.wrapped and all(row == [] for row in rows)
        ):
            return "no_diagnostic"
        return "unverified"
    if reason == "jq_fallback":
        if category == "jq_syntax" and jq_fallback.confirmed(params["jq_expr"], data["stderr"]):
            return "exact"
    elif reason == "address_index":
        entry = endpoint_retry._request(request, issued, turn)
        observed = endpoint_retry._observation(entry, reply, turn + 1)
        if observed["category"] == "unverified" or observed.get("inconsistent"):
            return "unverified"
        if observed.get("issue") == "untested_address":
            return "untested_address"
        if observed.get("issue") == reason:
            if endpoint_scope.pending_issue(entry.params, entry.shape, require_known=True):
                return "unverified"
            return "exact"
    elif category == "columns" and reason in ("service_columns", "service_label"):
        plan = table_columns._plan(params, data)
        if plan and plan[0] == reason:
            return "exact"
    elif category == "selector" and reason == "literal_field_selector" and _explicit_selector(params, data):
        return "exact"
    if category == _CODE[reason]:
        return "category_only"
    if category in ("empty", "nonempty"):
        return "no_diagnostic"
    return "different_error"
