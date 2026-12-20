"""Optional display-count comparisons for the latest completed batch of Holmes log reads.

Only counts from a validated reply. No target preference or authorization to
retry, and no claim about future log retention, transport or token limits.
"""

from __future__ import annotations

from triage import (
    drift_log_followup,
    drift_prompt,
    log_funnel,
    log_pages,
    log_preview,
    log_retry_bounds,
    log_stages,
    log_time,
    query_review,
    tool_coach,
    tool_evidence,
    tool_retry_context,
    turn_replay,
)
from triage.dispatch_review import _require

_TOOL = "fetch_pod_logs"


def _page_counts(request, reply, *, verify_lines=False):
    """Read verified nonempty pages, including equal counts and untruncated displays."""
    fn = request["function"]
    if (
        fn["name"] != _TOOL
        or reply.get("name") != _TOOL
        or not tool_retry_context._plain(request, reply)
        or not tool_evidence.status_ok(reply, "success")
    ):
        return None
    sent = query_review._object(fn["arguments"])
    if not sent or not sent.get("filter") or sent.get("exclude_filter") is not None:
        return None
    # Validate the actual caller's arguments first. The formatter may have
    # supplied a missing exclude_filter as null, never the other way round.
    state, text = turn_replay.visible_body(sent, reply, _TOOL)
    if state != "verified":
        return None
    params = {"exclude_filter": None, **sent}
    if (
        not log_stages._scope(params)
        or not params["filter"].strip()
        or any(log_time.timestamp_ns(params[k]) is None for k in ("start_time", "end_time"))
    ):
        return None
    counts = log_funnel._formatted_totals(params, text, stages=True)
    if (
        not counts
        or counts["multiple_containers"]
        or not (0 < counts["shown"] <= counts["available"] <= counts["matched"])
    ):
        return None
    # The shared formatter also supports open windows. Here require a closed
    # absolute interval and the authentic formatter timestamp.
    _, footer = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    if not log_pages._time_bounds(params, footer, require_closed=True):
        return None
    # Only verify supported literal alternatives. Other patterns remain
    # formatter counts, without trying to evaluate the supplied expression.
    if (verify_lines or log_retry_bounds._literals(params["filter"])) and not drift_log_followup.displayed(
        params, text, counts
    ):
        return None
    return {k: counts[k] for k in ("matched", "available", "shown")}


def _full_displays(history):
    """Only use pages where the complete display and its literal matches can be checked."""
    turn, _ = drift_prompt._checked_history(history)
    pages = []
    for pos, req, reply in tool_coach._arrivals(history):
        _require(pos["turn"] == turn)
        counts = _page_counts(req, reply, verify_lines=True)
        if counts and counts["matched"] > counts["available"] == counts["shown"]:
            pages.append({**pos, **counts})
    return {"through_turn": turn, "pages": pages}


def _counts(request, reply, *, allow_equal=False):
    counts = _page_counts(request, reply)
    if (
        counts
        and counts["shown"] < counts["available"]
        and (counts["available"] < counts["matched"] or allow_equal is True)
    ):
        return counts
    return None


def review(history, *, budget=None):
    """Use a host-supplied line cap only to filter discrepancies, never to rank pages."""
    _require(budget is None or (type(budget) is int and budget > 0))
    turn, _ = drift_prompt._checked_history(history)
    pages = []
    for pos, req, reply in tool_coach._arrivals(history):
        _require(pos["turn"] == turn)
        counts = _counts(req, reply)
        if not counts:
            continue
        shown, available, matched = counts["shown"], counts["available"], counts["matched"]
        if budget is not None and not available <= budget < matched:
            continue
        omitted = available - shown
        note = (
            f"#{pos['issued']} 页脚显示文本命中 {matched} 行，工具按时间筛选后剩 {available} 行，"
            f"已展示 {shown} 行，省略 {omitted} 行。"
            f"对同一份输入只改 limit，按行数至少需 {available}。"
            "实际重查仍需核实日志留存和回包是否完整。"
        )
        pages.append({**pos, **counts, "omitted": omitted, "note": note})
    return {"through_turn": turn, "budget": budget, "pages": pages}
