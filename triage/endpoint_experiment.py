"""Identify and count genuine per-result EndpointSlice hints before admitting a batch answer."""

from __future__ import annotations

from collections import Counter

from triage import endpoint_feedback as feedback
from triage import holmes_io, log_status_run, query_review, tool_evidence, trajectory

MODE = "endpoint_feedback_mode"
COUNT = "endpoint_hint_count"
_OTHER = {
    *log_status_run.FIELDS,
    "log_feedback_mode",
    "cart_feedback_mode",
    "cart_hint_count",
    "coach_feedback_mode",
    "coach_hint_count",
}


def _headers(data):
    for field in ("messages", "conversation_history"):
        messages = data.get(field)
        if not isinstance(messages, list):
            continue
        for msg in messages:
            if (
                isinstance(msg, dict)
                and msg.get("role") == "tool"
                and tool_evidence.metadata_field(msg.get("content"), feedback.KEY)
            ):
                yield msg


def marked(data):
    return MODE in data or COUNT in data or any(_headers(data))


def _mentions_slice(request, result):
    """One surviving copy of the target is enough to prevent counting a damaged reply as a clean zero."""
    args = query_review._object(request.get("function", {}).get("arguments")) or {}
    params = result.get("params")
    data = query_review._object(result.get("data")) or {}
    scope = data.get("scope")
    return any(
        isinstance(source, dict)
        and isinstance(source.get(key), str)
        and source[key].lower() == "endpointslices"
        for source, key in ((args, "kind"), (params, "kind"), (scope, "resource"))
    )


def _verified_count(data):
    calls = data.get("tool_calls", [])
    indexes = {
        i
        for i, c in enumerate(calls, 1)
        if c.get("tool_name") == feedback.TOOL
        and isinstance(c.get("result"), dict)
        and c["result"].get("status") == "success"
    }
    if not indexes:
        return None if any(_headers(data)) else 0
    history = holmes_io.history(data)
    if not history:
        return None
    tags = Counter(msg.get("tool_call_id") for msg in _headers({"messages": history}))
    linked = {
        item["call"]: (item, pair)
        for item, pair in query_review._linked_queries(data, trajectory.review(data))
        if item["kind"] == "jq"
    }
    if linked.keys() != indexes:
        return None
    requests = {
        req["id"]: req
        for message in history
        if message.get("role") == "assistant"
        for req in message.get("tool_calls") or []
    }
    expected = Counter()
    for i, (item, pair) in linked.items():
        call = calls[i - 1]
        result = call["result"]
        if item["category"] == "unknown" and _mentions_slice(requests[call["tool_call_id"]], result):
            return None
        if pair and feedback.advice(pair[0], result.get("data")):
            expected[call["tool_call_id"]] += 1
    return sum(tags.values()) if tags == expected else None


def check(data, mode):
    """Return a fixed diagnostic and a verified count. The archive cannot declare its own count."""
    if mode is None:
        return ("unexpected_endpoint_feedback_mode" if marked(data) else None), None
    if mode != feedback.MODE or data.get(MODE) != mode or COUNT in data or _OTHER.intersection(data):
        return "unexpected_endpoint_feedback_mode", None
    if data.get("prompt_version") != "v4":
        return "unexpected_prompt_version", None
    try:
        count = _verified_count(data)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        count = None
    if count is None:
        return "invalid_endpoint_feedback", None
    return None, count


def check_index(row, mode):
    if mode is None:
        valid = not marked(row)
    elif mode != feedback.MODE or _OTHER.intersection(row):
        valid = False
    elif row.get("error"):
        valid = row.get(MODE) == mode and COUNT not in row
    else:
        valid = (
            row.get(MODE) == mode
            and row.get("prompt_version") == "v4"
            and holmes_io.valid_counter(row.get(COUNT))
            and holmes_io.valid_counter(row.get("tool_calls"))
            and row[COUNT] <= row["tool_calls"]
        )
    if not valid:
        raise SystemExit("batch parameters changed or inconsistent EndpointSlice feedback; choose a new tag")
