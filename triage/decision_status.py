"""Which visible frontend pages contain literal 500s only in incidental fields?"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from uuid import UUID

from triage import (
    decision_recovery,
    holmes_io,
    log_funnel,
    log_preview,
    log_retry_bounds,
    log_stages,
    log_status,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)

_TOOL = "fetch_pod_logs"
_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z", re.ASCII)


def _bucket(text):
    """Account for every literal occurrence. Never convert a float such as 5e2 to text."""
    if "500" not in text or "\\" in text:
        return None
    row = holmes_io.parse_object(text)
    stamp, identity = row.get("timestamp"), row.get("http.req.id")
    if (
        not isinstance(stamp, str)
        or not _STAMP.fullmatch(stamp)
        or not isinstance(identity, str)
        or len(identity) != 36
    ):
        return None
    datetime.fromisoformat(stamp)
    if str(UUID(identity)) != identity:
        return None
    if "http.resp.status" in row:
        status = row["http.resp.status"]
        if type(status) is not int or not 100 <= status <= 599 or status == 500:
            return None
    elif row.get("message") == "request complete":
        return None
    ms = row.get("http.resp.took_ms", 0)
    if type(ms) is not int or ms < 0:
        return None
    # Unescaped strings and nonnegative JSON integers have the same spelling
    # in this count as on the wire. A key, a nested value or a path can't borrow a hit.
    counts = {
        "timestamp": stamp.count("500"),
        "request_id": identity.count("500"),
        "duration": str(ms).count("500"),
    }
    if sum(counts.values()) != text.count("500"):
        return None
    sources = [k for k, v in counts.items() if v]
    return sources[0] if len(sources) == 1 else "multiple"


def _page(request, reply):
    fn = request["function"]
    if (
        fn["name"] != _TOOL
        or reply.get("name") != _TOOL
        or reply.get("status", "success") != "success"
        or not tool_retry_context._plain(request, reply)
    ):
        return None
    params = query_review._object(fn["arguments"])
    if (
        log_stages._scope(params) != "frontend"
        or len(params["pod_name"]) > 63
        or not log_status.refine(params["filter"])
        or (params["exclude_filter"] and not log_retry_bounds._literals(params["exclude_filter"]))
    ):
        return None
    state, text = turn_replay.visible_body(params, reply, _TOOL)
    if (
        state != "verified"
        or not (page := log_funnel.visible_totals(params, text))
        or page["multiple_containers"]
    ):
        return None
    body, _ = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    others = decision_recovery._literal("|".join(p for p in params["filter"].split("|") if p != "500"))
    exclude = decision_recovery._literal(params["exclude_filter"])
    counts = Counter()
    for line in body.splitlines():
        if others.search(line) or (exclude and exclude.search(line)) or not (field := _bucket(line)):
            return None
        counts[field] += 1
    if not counts or sum(counts.values()) != page["shown"]:
        return None
    return {"shown": page["shown"], "available": page["available"], "fields": dict(counts)}


def collect(history, *, latest_only=True):
    """Read a validated history up to the next decision. No archive or candidate action needed."""
    if latest_only and (not history or history[-1]["role"] != "tool"):
        return []
    found = []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=latest_only):
        try:
            if facts := _page(req, reply):
                found.append({**pos, **facts})
        except tool_coach._INVALID:
            # An unrecognized page cannot erase a verified page from a sibling.
            continue
    return sorted(found, key=lambda p: (p["visible_from"], p["issued"]))
