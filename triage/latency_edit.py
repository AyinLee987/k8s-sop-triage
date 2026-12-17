"""A private, review-only qualification of a single unsupported zero-contribution statement."""

from __future__ import annotations

from triage import (
    failure_timing,
    latency_claim,
    latency_sensitivity,
    population_ranks,
    symptom_scope,
)
from triage.frontend_failures import evidence


def _replacement(statement, timing, view):
    target = statement.target
    if statement.kind.startswith("card"):
        if view["kind"] not in ("conditional_card", "current_card"):
            return None
        link = "这笔拒卡是否计入该批样本仍需逐笔核对。"
        if statement.kind == "card_counts":
            if view["kind"] == "current_card":
                n, k = view["requests"], view["orders"]
            else:
                n, k = view["requests"][0], view["orders"][0]
            p, q = statement.rates
            lead = (
                f"监控摘要中，{n} 个请求有 1 个 5xx（{p}%），{k} 笔下单有 1 笔失败（{q}%）。"
                f"前端日志可见一笔拒卡下单返回 500，耗时 {timing['failed']['min_ms']} 毫秒。"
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


def _current_card(raw, report, timing, calls):
    """A qualification only. Do not compute ranks after removal or authorize a scope change."""
    from triage import claim_focus

    if timing["kind"] != "card_rejection":
        return None
    lines = [
        line.removeprefix(symptom_scope.MARKER)
        for line in symptom_scope._user_lines(raw)
        if line.startswith(symptom_scope.MARKER)
    ]
    if (
        len(lines) != 1
        or not (clock := symptom_scope.CLOCK_SUMMARY.fullmatch(lines[0]))
        or "（按请求编号核对）" not in lines[0]
    ):
        return None
    stats = symptom_scope.monitor(raw)
    ranks = population_ranks.read(raw)
    failed = timing["failed"]
    if (
        not stats
        or not stats["http_5xx"] == stats["failed"] == stats["card_refusals"] == 1
        or not 2 <= stats["orders"] <= stats["requests"] <= 10_000
        or clock[4] + "%" != f"{round(stats['slow'] / stats['requests'], 3):.1%}"
        or not ranks
        or ranks["checkout_p50_ms"] is None
        or failed["count"] != 1
        or type(failed["min_ms"]) is not int
        or failed["min_ms"] != failed["max_ms"]
        or failed["min_ms"] < 0
        or not claim_focus._subject(raw, report, timing, calls)
    ):
        return None
    return {
        "kind": "current_card",
        "claim": timing["draft"]["field"],
        "requests": stats["requests"],
        "orders": stats["orders"],
    }


def _assess(raw, trace, report, *, wording_only):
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
    calls = {timing["failed"]["call"], *(p["call"] for p in timing["checkout"]["pages"])}
    view = latency_sensitivity.inspect(raw, timing)
    if view is None and wording_only:
        view = _current_card(raw, report, timing, calls)
    if not view or not (statement := latency_claim.identify(raw, timing)):
        return None
    change = _replacement(statement, timing, view)
    if not change:
        return None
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


def assess(raw, trace, report):
    """Require full sample sensitivity evidence for the independent scope trial."""
    return _assess(raw, trace, report, wording_only=False)


def propose(raw, trace, report):
    result = _assess(raw, trace, report, wording_only=True)
    return result[0] if result else None
