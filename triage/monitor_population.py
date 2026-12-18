"""Check visible frontend observations against the original user summary before the next turn.

Count only checked business completions. Rebuild the view on every completed
prefix so contradictory identities can withdraw an earlier warning.
"""

from __future__ import annotations

from collections import Counter

from triage import (
    dispatch_review,
    monitor_log_scope,
    population,
    population_ranks,
    request_sample,
    symptom_scope,
    tool_coach,
)


def _tally(history):
    counts, sources = Counter(), {}
    arrivals = tool_coach._arrivals(history, latest_only=False)
    for pos, obs, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        group = request_sample.category(item)
        if not group:
            continue
        counts[group, item.ms] += 1
        monitor_log_scope._add_reference(sources, pos, obs)
    return counts, list(sources.values())


def inspect(history):
    """Read only one complete, uncompressed prefix. A zero lower bound cannot establish agreement."""
    try:
        turn, _ = dispatch_review._inventory(history, complete=True)
        history = list(history)
        base = {"version": 1, "through_turn": turn}
        stats = monitor_log_scope._summary(history)
        if stats is None:
            return {**base, "state": "unavailable"}
        record = {"messages": history}
        _, checkout = symptom_scope.monitor_bounds(record)
        tally, sources = _tally(history)
        view = population._summary(tally, stats, checkout, population_ranks.read(record))
        visible, minimum = view["count"], view["unmatched_min"]
        if not visible:
            return {**base, "state": "unavailable"}
        base.update(visible=visible, monitor_requests=stats["requests"])
        if not minimum:
            return {**base, "state": "no_verified_excess"}
        rank_min = view["ranks"]["unmatched_min"] if view["ranks"] else None
        dispatch_review._require(
            0 < minimum <= visible == sum(s["distinct"] for s in sources)
            and minimum == max(view["count_min"], rank_min or 0)
        )
        explanation = population._evidence(view)
        if minimum <= view["count_min"]:
            explanation += f"。已核实的 {visible} 条完成记录中至少 {minimum} 条无法同时计入这份摘要"
        return {
            **base,
            "state": "check_scope",
            "unaccounted_min": minimum,
            "count_min": view["count_min"],
            "rank_min": rank_min,
            "excess": view["excess"],
            "sources": sources,
            "advice": (
                f"{explanation}。"
                "请先核对采样时段、实例和请求范围。不能据此指定哪一笔在窗外或判断故障原因。"
            ),
        }
    except dispatch_review._INVALID:
        return {"version": 1, "state": "invalid"}


def review(history):
    """A missing current alert clears the caller's previous display."""
    note = inspect(history)
    return note if note["state"] == "check_scope" else None
