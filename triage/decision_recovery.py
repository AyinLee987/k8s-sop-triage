"""Verified later field observations in one Holmes prefix. No diagnosis or execution."""

from __future__ import annotations

from triage import (
    endpoint_progress,
    endpoint_retry,
    holmes_io,
    query_review,
    tool_coach,
    tool_retry_context,
)


def _keep(recovered, origin, page, fields, missing):
    """Keep the earliest best single page. Only identical field sets can share a tie."""
    if page["turn"] < origin["visible_from"]:
        return
    source = origin["issued"]
    visible = page["visible_from"]
    old = recovered.get(source)
    if old:
        rank = (len(missing), visible)
        previous = (len(old["missing"]), old["visible_from"])
        if rank >= previous:
            if rank == previous and fields == old["fields"] and missing == old["missing"]:
                old["issued"].append(page["issued"])
            return
    recovered[source] = {
        "state": "partial" if missing else "full",
        "issued": [page["issued"]],
        "visible_from": visible,
        "fields": list(fields),
        "missing": list(missing),
    }


def _endpoints(messages, arrivals, recovered):
    updates = {
        pos["visible_from"] for pos, req, _ in arrivals if req["function"]["name"] == endpoint_retry._TOOL
    }
    decisions = (i for i, msg in enumerate(messages) if msg["role"] == "assistant")
    # Each update can repeat the whole group's history. Count only pages just seen.
    for turn, i in enumerate(decisions, 1):
        if turn not in updates:
            continue
        for group in endpoint_progress.at_decision(messages[:i]):
            for page in group["pages"]:
                if page["issued"] not in group["new_pages"]:
                    continue
                for origin in group["errors"]:
                    _keep(recovered, origin, page, page["fields"], page["missing"])


def _logs(arrivals, recovered):
    origins = []
    for pos, request, reply in arrivals:
        fn = request["function"]
        if fn["name"] != "fetch_pod_logs":
            continue
        try:
            if not tool_retry_context._plain(request, reply):
                continue
            advice = tool_coach._log(pos, request, reply)
            if advice and advice.summary["code"] == "log_unquoted":
                origins.append((pos, advice.params))
                continue
            params = query_review._object(fn.get("arguments"))
            matches = [origin for origin, fixed in origins if holmes_io._same_json(params, fixed)]
            if matches and tool_retry_context._response(request, reply, fn["name"], params) == "nonempty":
                for origin in matches:
                    _keep(recovered, origin, pos, ["logs"], [])
        except tool_coach._INVALID:
            continue


def collect(messages):
    """Map source issue numbers to later visible evidence before the pending assistant."""
    try:
        if not messages or messages[-1]["role"] != "assistant":
            return {}
        seen_action = False
        for msg in messages:
            if msg["role"] == "assistant":
                seen_action = True
            elif seen_action and msg["role"] != "tool":
                return {}
        arrivals = tool_coach._arrivals(messages, latest_only=False)
    except tool_coach._INVALID:
        return {}
    recovered = {}
    _endpoints(messages, arrivals, recovered)
    _logs(arrivals, recovered)
    return recovered
