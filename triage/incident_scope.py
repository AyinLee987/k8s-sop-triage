"""Separate a visible checkout refusal from the user's latency complaint."""

from __future__ import annotations

from triage import (
    decision_scope,
    dispatch_review,
    latency_filters,
    monitor_log_scope,
    symptom_scope,
)


def inspect(history):
    """Transport result for a completed uncompressed prefix. Clear old notices on every other state."""
    try:
        turn, _ = dispatch_review._inventory(history, complete=True)
    except dispatch_review._INVALID:
        return {"version": 1, "state": "invalid"}
    return review(history) or {"version": 1, "through_turn": turn, "state": "no_notice"}


def _bounds(stats):
    # The refusal count may be estimated. Use broader failure sets to
    # establish a lower bound without treating that estimate as a cap.
    if n := stats["slow_without_http_5xx_min"]:
        limit = f"至少 {n} 个未返回 5xx"
    elif stats["slow"] > stats["failed"]:
        limit = f"至少 {stats['slow'] - stats['failed']} 个不属于下单失败"
    else:
        return None
    if orders := stats["slow_checkout_not_failed_min"]:
        limit += f"，至少 {orders} 笔下单慢且未计为失败。两个下界可能重叠，不能相加"
    return f"初始摘要的 {stats['slow']} 个慢请求中，{limit}。"


def review(history, *, compacted=False, verify_rows=False) -> dict | None:
    """Recompute after each complete, uncompacted batch. None retires any prior notice."""
    if compacted is not False:
        return None
    try:
        turn, issued = dispatch_review._inventory(history, complete=True)
        history = list(history)
        stats = monitor_log_scope._summary(history)
        if (
            not stats
            or not stats["card_refusals"]
            or not symptom_scope._slow_complaint({"messages": history})
        ):
            return None
        if not (bounds := _bounds(stats)):
            return None

        # Cite one example, even when multiple distinct requests qualify.
        # _observations checks conflicts across the entire visible prefix.
        events = decision_scope._observations(history, verify_rows=verify_rows)
        event = next((e for e in events if e["kind"] == "card_rejection"), None)
        if not event or not latency_filters.source(history, event):
            return None
        replies = [issued[m["tool_call_id"]] for m in history if m["role"] == "tool"]
        returned = replies.index(event["issued"]) + 1
        return {
            "version": 1,
            "state": "check_scope",
            "through_turn": turn,
            "source": {**event, "returned": returned},
            "measurement": stats,
            "advice": (
                f"主诉是变慢且未报错。{bounds}"
                f"第 {event['issued']} 次调用（第 {returned} 个回包）的前端日志第 {event['error_line']}、"
                f"{event['completion_lines'][0]} 行显示同一笔下单拒卡并返回 HTTP 500，"
                "未证实与摘要中的拒卡是同一笔。请在 explanation 中说明这笔失败。"
                "仅凭拒卡不能将其列为主诉变慢的独立根因，也不能断言影响为零。"
                "请另查慢请求在支付服务的耗时和共享资源排队证据。"
            ),
        }
    except dispatch_review._INVALID:
        return None
