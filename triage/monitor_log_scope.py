"""Check the initial 5xx count against distinct, already visible frontend completions.

A pigeonhole bound, never a timestamp join. Recompute after every completed
batch because contradictory records can retire an earlier request identity.
"""

from __future__ import annotations

from triage import cart_request_review, dispatch_review, population_ranks, tool_coach
from triage import visible_failures as vf


def _distinct(arrivals):
    """Resolve conflicting pages before deduplicating visible business completions."""
    pages, facts, conflicts = cart_request_review._read_pages(arrivals, fill_log_default=True)
    seen = set()
    for pos, page, _ in pages:
        keys = {kinds[vf._DONE]: key for key, kinds in page.items() if vf._DONE in kinds}
        for obs in vf._observations(page, facts, conflicts):
            key = keys[obs.completion_line]
            if key not in seen:
                seen.add(key)
                yield pos, obs, facts[key, vf._DONE]


def _add_reference(sources, pos, obs):
    issued = pos["issued"]
    ref = sources.setdefault(
        issued,
        {"turn": pos["turn"], "issued": issued, "first_line": obs.completion_line, "distinct": 0},
    )
    ref["distinct"] += 1
    ref["first_line"] = min(ref["first_line"], obs.completion_line)


def _sources(arrivals):
    sources = {}
    for pos, obs, _ in _distinct(arrivals):
        if not 500 <= obs.status < 600:
            continue
        _add_reference(sources, pos, obs)
    yield from sources.values()


def _summary(history):
    # Never combine a changed user question with earlier tools.
    started = False
    users = 0
    for message in history:
        if message["role"] == "assistant":
            if not message.get("tool_calls"):
                return None
            started = True
        elif message["role"] != "tool":
            if started:
                return None
            users += message["role"] == "user"
    if users != 1:
        return None
    return population_ranks.checked_counts({"messages": history})


def inspect(history):
    """One public result per completed batch, even for a missing or invalid input."""
    try:
        turn, _ = dispatch_review._inventory(history, complete=True)
        stats = _summary(history)
        if not stats:
            return {"version": 1, "through_turn": turn, "state": "unavailable"}
        reported = stats["http_5xx"]
        sources = list(_sources(tool_coach._arrivals(history, latest_only=False)))
        observed = sum(row["distinct"] for row in sources)
        if observed <= reported:
            return {
                "version": 1,
                "through_turn": turn,
                "state": "no_verified_excess",
                "monitor_5xx": reported,
                "visible_5xx": observed,
            }
        excess = observed - reported
        limit = (
            "不能据此判断具体哪几笔未计入。" if reported else "按相同统计口径，这些失败请求都无法计入该摘要。"
        )
        return {
            "version": 1,
            "through_turn": turn,
            "state": "check_scope",
            "monitor_5xx": reported,
            "visible_5xx": observed,
            "unaccounted_min": excess,
            "sources": sources,
            "advice": (
                f"初始监控摘要记录 {reported} 个前端 5xx，已展示的前端日志去重后有 {observed} 个。"
                f"至少 {excess} 个无法同时计入这份摘要。{limit}"
                "请核对采样时段和请求范围。不能据此断定事件发生在窗口外、监控故障或对延迟没有影响。"
            ),
        }
    except dispatch_review._INVALID:
        return {"version": 1, "state": "invalid"}


def review(history):
    """Snapshot for a completed, uncompacted prefix. Callers must clear obsolete notices."""
    result = inspect(history)
    return result if result["state"] == "check_scope" else None
