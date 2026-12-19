"""Time-only lookup for a verified terminal choice, without an archive.

The caller has checked the choice, message sequence, and uncompacted
history. No message, ID, wall time, user query or inferred claim is emitted.
"""

from __future__ import annotations

from itertools import islice

from triage import (
    cart_claim,
    clock_evidence,
    drift_answer,
    drift_log_followup,
    log_funnel,
    log_pages,
    log_preview,
    log_stages,
    log_time,
    query_review,
    tool_coach,
    tool_evidence,
    tool_retry_context,
    turn_replay,
)

_TOOL = "fetch_pod_logs"
_GROUPS = (("matches", "count"), ("near", "near_count"), ("mixed", "mixed_count"))


def _service(params):
    if service := log_stages._scope(params):
        return service
    # This lookup only needs visible candidates. A UTC start with an
    # explicitly empty end is bounded again by the validated footer and
    # visible_times. Never use that bound as proof of interval coverage.
    service = log_stages._request_service(params)
    if service and params["end_time"] in (None, ""):
        start = params["start_time"]
        if log_time.timestamp_ns(start) is not None and start.endswith(("Z", "+00:00")):
            return service
    return None


def _page(pos, request, reply):
    if (
        reply.get("name") != _TOOL
        or not tool_retry_context._plain(request, reply)
        or not tool_evidence.status_ok(reply, "success")
    ):
        return None
    sent = query_review._object(request["function"]["arguments"])
    if not sent:
        return None
    status, text = turn_replay.visible_body(sent, reply, _TOOL)
    # The serializer may supply only this omitted null. Never drop a supplied
    # field before checking the echo against the actual request.
    params = {"exclude_filter": None, **sent}
    if (
        status != "verified"
        or not (service := _service(params))
        or not (info := log_funnel._formatted_totals(params, text))
    ):
        return None
    body, footer = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    multiple = info["multiple_containers"]
    if not multiple and service == "frontend" and not log_pages._frontend_scope(body, params, footer):
        return None
    prefix = f"{params['pod_name']}/server: "
    rows = [
        (i, line.removeprefix(prefix))
        for i, line in enumerate(body.splitlines(), 1)
        if not multiple or line.startswith(prefix)
    ]
    # Check each supported literal predicate independently, even if the other
    # one is an opaque expression. Never evaluate caller-provided patterns.
    for key in ("filter", "exclude_filter"):
        if not params[key]:
            continue
        rule = drift_log_followup._rule(
            {"filter": None, "exclude_filter": None, key: params[key]}, quoted=True
        )
        if rule and any(not rule(line) for _, line in rows):
            return None
    if not rows:
        return None
    counts = info["total"], info["shown"], info["available"], info["available"] - info["shown"]
    event = {"call": pos["issued"], "visible_from": pos["visible_from"], "service": service}
    return event, rows, footer, counts, multiple, params


def _citation(quote, rows, mixed):
    i, j, n, clock = quote
    result = {"field": f"root_causes.{i}.evidence.{j}", "ordinal": n, "precision_ns": clock.resolution}
    # The old index uses nearby words to order a human review. No lexical
    # inference here, even a denial can mention an event before this time.
    comparison = clock_evidence._compare(clock, rows, mixed)
    for key, count in _GROUPS:
        result[count] = comparison[count]
        result[key] = [
            {
                "issued": r["call"],
                **{k: r[k] for k in ("visible_from", "line", "service", "kind", "delta_ns")},
            }
            for r in comparison[key]
        ]
    return result


def _review(history):
    """Only on the single verified selected answer. No earlier draft or file lookup."""
    message = {k: v for k, v in history[-1].items() if k != "token_count"}
    if len(message["content"]) > drift_answer._MAX_CHARS:
        return {"state": "not_checked", "reason": "length"}
    report = cart_claim._report(message)
    if report is None:
        return {"state": "not_checked", "reason": "format"}
    quotes = list(islice(clock_evidence._report_quotes(report), 129))
    if len(quotes) > 128:
        return {"state": "not_checked", "reason": "limit"}
    if not quotes:
        return {"state": "checked", "recognized": 0, "citations": []}

    requests = [
        entry
        for entry in tool_coach._arrivals(history[:-1], latest_only=False)
        if entry[1]["function"]["name"] == _TOOL
    ]
    if sum(len(reply["content"]) for _, _, reply in requests) > 8_000_000:
        return {"state": "not_checked", "reason": "limit"}
    index = clock_evidence._index_pages(p for entry in requests if (p := _page(*entry)))
    if index is None:
        return {"state": "not_checked", "reason": "limit"}
    pages, single, mixed = index
    coverage = {"recognized": len(quotes), "log_requests": len(requests), "indexed_pages": len(pages)}
    if not pages:
        return {"state": "not_checked", "reason": "no_pages", **coverage}
    if (len(single) + len(mixed)) * len(quotes) > 2_000_000:
        return {"state": "not_checked", "reason": "limit", **coverage}
    return {"state": "checked", **coverage, "citations": [_citation(q, single, mixed) for q in quotes]}
