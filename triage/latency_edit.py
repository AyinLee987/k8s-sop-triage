"""A private, review-only qualification of a single unsupported zero-contribution statement."""

from __future__ import annotations

from triage import failure_timing, latency_claim, latency_sensitivity, symptom_scope
from triage.frontend_failures import evidence


def _replacement(statement, timing, view):
    target = statement.target
    if statement.kind.startswith("card"):
        if view["kind"] != "conditional_card":
            return None
        link = "这笔拒卡是否计入该批样本仍需逐笔核对。"
        if statement.kind == "card_counts":
            n, k = view["requests"][0], view["orders"][0]
            p, q = statement.rates
            lead = (
                f"监控摘要中，{n} 个请求有 1 个 5xx（{p}%），{k} 笔下单有 1 笔失败（{q}%）。"
                f"前端日志可见一笔拒卡下单返回 500，耗时 {view['removed_ms']} 毫秒。"
            )
        else:
            lead = "。"
        return lead + link + f"仅凭这些计数和完成日志，无法量化拒卡对{target}的影响。"
    if view["kind"] != "outside_count" or view["possible_500_members"] != 0:
        return None
    if statement.kind == "cart_counts":
        lead = "。"
    else:
        lead = f"日志显示 {view['failed_requests']} 笔 {timing['method']} /cart 返回 500。"
    return (
        lead
        + "摘要计入的 5xx 为零，这些请求未直接计入该统计。"
        + f"仅凭这些记录，无法断定它们发生在监控窗口外，也无法量化对{target}的影响。"
    )


def assess(raw, trace, report):
    """Rebuild evidence from visible tool pages and the user's own initial summary."""
    if not any(
        isinstance(c.get("explains"), str) and symptom_scope.ZERO.search(c["explains"])
        for c in report["root_causes"]
    ):
        return None
    scope = symptom_scope.inspect(raw, trace, evidence(raw, trace["events"]))
    timing = failure_timing.inspect(raw, trace, scope)
    if not timing or not timing["draft"] or timing["checkout"]["conflict_pages"]:
        return None
    if not (view := latency_sensitivity.inspect(raw, timing)) or not (
        statement := latency_claim.identify(raw, timing)
    ):
        return None
    change = _replacement(statement, timing, view)
    if not change:
        return None
    calls = {timing["failed"]["call"], *(p["call"] for p in timing["checkout"]["pages"])}
    edit = {
        "code": "latency_contribution",
        "field": view["claim"],
        "start": statement.start,
        "end": statement.end,
        "replacement": change,
        "calls": sorted(calls),
        "basis": view["kind"],
        "visible_from": timing["visible_from"],
    }
    return edit, scope["measurement"], timing


def propose(raw, trace, report):
    result = assess(raw, trace, report)
    return result[0] if result else None
