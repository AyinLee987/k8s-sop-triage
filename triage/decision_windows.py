"""Hypothetical executor behavior from a public draft, independent of replies."""

from __future__ import annotations

from triage import (
    decision_log_time,
    log_precision,
    log_window_preflight,
    query_review,
    tool_retry_context,
)


def parameters(request):
    fn = request["function"]
    if fn["name"] == "fetch_pod_logs" and tool_retry_context._plain(request, {}):
        value = query_review._object(fn["arguments"])
        if value:
            return decision_log_time._expanded(value)
    return None


def compare(params):
    a = log_window_preflight.predict(params, mode=log_window_preflight.UPSTREAM)
    b = log_window_preflight.predict(params, mode=log_precision.MODE)
    if a and b and not b.disjoint and b.effective == a.requested:
        return a
    return None


def checks(turn, drafts):
    """This is an executor comparison. Do not add these to action errors."""
    for number, request in drafts:
        window = compare(parameters(request))
        if window and window.disjoint:
            yield {"turn": turn, "issued": number, **window.offsets()}
