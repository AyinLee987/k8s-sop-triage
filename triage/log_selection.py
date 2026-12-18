"""Report measured removals by the literal null exclusion in the just-completed batch.

Only the visible request and reply are available. Never interpret a removed
line's contents, clear a filter or recommend repeating the same query.
"""

from __future__ import annotations

import re

from triage import (
    dispatch_review,
    log_funnel,
    log_handoff,
    log_preview,
    log_retry,
    log_retry_bounds,
    log_stages,
    query_review,
    tool_coach,
    tool_evidence,
)


def _consistent(body, multiple, pod):
    """Holmes filters log.content before adding at most one container label."""
    if not multiple:
        return "null" not in body.lower()
    for row in body.splitlines():
        label, sep, content = row.partition(": ")
        name = label.removeprefix(pod + "/")
        if not sep or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name):
            return False
        if "null" in content.lower():
            return False
    return True


def _notice(position, request, reply):
    fn = request["function"]
    if fn["name"] != log_retry.TOOL:
        return None
    params = query_review._object(fn["arguments"])
    if not log_stages._request_service(params) or params["exclude_filter"] != "null":
        return None
    issue, text = tool_evidence.unpack(
        reply["content"], params, request["id"], log_retry.TOOL, require_echo=True
    )
    if issue or not text or log_preview.clipped(text):
        return None
    page = log_handoff._empty_counts(params, text)
    if page:
        status, shown, available = "no_data", 0, 0
    else:
        page = log_funnel._formatted_totals(params, text, stages=True)
        if not page:
            return None
        status, shown, available = "success", page["shown"], page["available"]
    if not tool_evidence.status_ok(reply, status) or not page["excluded"]:
        return None
    # Apply only a literal implication. Never compile a supplied expression.
    literals = log_retry_bounds._literals(params["filter"] or "")
    forced = literals and all("null" in word for word in literals)
    if forced and page["matched"] != page["excluded"]:
        return None
    # A retained occurrence would contradict this case-insensitive exclusion.
    body, _ = log_preview.split_output(text.lstrip("\n"))
    if not _consistent(body, page["multiple_containers"], params["pod_name"]):
        return None
    order = "在时间筛选前" if params["start_time"] or params["end_time"] else ""
    advice = (
        f"排除条件按文本 null 匹配，{order}移除了 {page['excluded']:,} 行。"
        "它也会匹配结构化字段里的空值。"
    )
    if forced:
        advice += "包含条件命中的每一行都会被排除，换时间窗也无法保留匹配行。"
    if page["multiple_containers"]:
        advice += "计数为多容器合计。"
    advice += "请核对是否需要此条件。无法确认被移除的行是否在目标时段内或含有故障证据。"
    return {
        "issued": position["issued"],
        "total": page["total"],
        "matched": page["matched"],
        "excluded": page["excluded"],
        "available": available,
        "shown": shown,
        "multiple_containers": page["multiple_containers"],
        "advice": advice,
    }


def inspect(history):
    """Observe one complete history ending in tool replies. No archive or future turn."""
    try:
        turn, issued = dispatch_review._inventory(history, complete=True)
        last = next(m for m in reversed(history) if m["role"] == "assistant")
        offset = len(issued) - len(last["tool_calls"])
        notices = []
        for position, request, reply in tool_coach._arrivals(history):
            try:
                note = _notice(position, request, reply)
            except dispatch_review._INVALID:
                continue
            if note:
                note["position"] = position["issued"] - offset
                notices.append(note)
        return {"version": 1, "state": "reviewed", "through_turn": turn, "notices": notices}
    except (*dispatch_review._INVALID, StopIteration):
        return {"version": 1, "state": "invalid"}
