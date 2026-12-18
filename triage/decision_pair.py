"""Reconcile the last complete batch with its own pre-dispatch checks.

Expose only positions and closed categories. A generic parse error cannot
independently confirm the location of a damaged argument.
"""

from __future__ import annotations

from triage import (
    decision_review,
    dispatch_review,
    endpoint_retry,
    endpoint_scope,
    jq_fallback,
    query_outcome,
    query_preflight,
    query_review,
    tool_review_card,
    turn_replay,
)

_require = dispatch_review._require


def _match(before, after, request, reply, turn):
    kind, reason = before["category"], before["reason"]
    code = after["diagnostic"]
    if kind == "arguments":
        if not after.get("field") or before.get("field") != after["field"]:
            return None
        if reason == "missing_value" and code == "log_missing_value":
            return "compatible"
        if reason in ("unquoted", "already_issued", "batch_collision", "check_repaired") and code in (
            "log_unquoted",
            "query_unquoted",
        ):
            return "compatible"
        return None
    if (
        kind in ("query_static", "table_columns", "table_retry")
        and code == "columns"
        and reason in ("service_columns", "service_label", "container_index")
        and after.get("projection") == reason
    ):
        return "specific"
    # A contextual warning can contain an additional static address warning.
    # Reconstruct the latter without parsing prose. The coach verifies the
    # matching address-string diagnostic, leaving any port concern open.
    if (
        code == "jq_index"
        and reason not in ("selector_conflict", "selector_unverified")
        and (
            (kind == "query_static" and reason == "address_index")
            or (
                kind == "endpoint"
                and query_preflight.risk(request, before["issued"], turn) == "address_index"
            )
        )
        and after.get("address_index") in ("direct", "nested")
        and (entry := endpoint_retry._request(request, before["issued"], turn))
        and entry.shape
        and not endpoint_scope.pending_issue(entry.params, entry.shape, require_known=True)
    ):
        return "specific"
    if kind == "query_static" and (reason, code) in (
        ("literal_field_selector", "selector"),
        ("jq_fallback", "jq_syntax"),
    ):
        fn = request["function"]
        params = query_review._object(fn["arguments"])
        status, body = turn_replay.visible_body(params, reply, fn["name"])
        if status != "verified":
            return None
        data = query_review._object(body)
        if code == "selector" and query_outcome._explicit_selector(params, data):
            return "specific"
        if code == "jq_syntax" and jq_fallback.confirmed(params["jq_expr"], data["stderr"]):
            return "specific"
    return None


def inspect(history):
    """Review the just-completed batch. Do not carry pairs into the next batch."""
    try:
        turn, issued = dispatch_review._inventory(history, complete=True)
        end = max(i for i, m in enumerate(history) if m["role"] == "assistant")
        batch = history[end]["tool_calls"]
        pending = decision_review.review(history[: end + 1])
        _require(pending["state"] == "tools" and pending["turn"] == turn)
        offset = len(issued) - len(batch)
        before = {row["issued"]: row for row in pending["notices"]}
        _require(len(before) == len(pending["notices"]))
        matches = []
        for item, request, reply in tool_review_card._items(history):
            number = item.summary["issued"]
            _require(number == issued[request["id"]] and item.summary["turn"] == turn)
            early = before.get(number)
            if early is None:
                continue
            _require(number == offset + early["position"])
            late = tool_review_card._entry(item.summary, request, shapes=True)
            status = _match(early, late, request, reply, turn)
            if status:
                matches.append(
                    {
                        "issued": number,
                        "position": early["position"],
                        "tool": late["tool"],
                        "diagnostic": late["diagnostic"],
                        "support": status,
                    }
                )
        return {"version": 1, "state": "reviewed", "through_turn": turn, "matches": matches}
    except dispatch_review._INVALID:
        return {"version": 1, "state": "invalid"}
