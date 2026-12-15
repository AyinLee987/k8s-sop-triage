"""Conditional sample sensitivity for an existing zero-contribution claim.

Consume the freshly computed private timing note. No membership, causal or
approval decisions, and no new tool access. All displayed ranks come from
the initial user message, not from stored private before/after measurements.
"""

from __future__ import annotations

import re

from triage import (
    holmes_io,
    population_ranks,
    rank_removal,
    remediate,
    route_prompt,
    symptom_scope,
)

_WITHDRAWAL = re.compile(
    r"撤回|撤销|作废|更正|仅供示例|引用.{0,8}(?:旧|错误|上次|他人)|只(?:是|作|为)?(?:示例|引用|引述)|"
    r"(?:错误|失效|无效)(?:报告|示例|数据|摘要)|不要(?:引用|采用|使用)|请勿|忽略(?:上述|上面|之前|前面|以上)|"
    r"\b(?:ignore|disregard|withdrawn?|retract(?:ed)?|supersed(?:ed|es)|invalid)\b",
    re.IGNORECASE,
)


def _initial(raw):
    from triage.reviewer import digest

    if (
        raw.get("messages")
        and raw.get("conversation_history")
        and digest(raw["messages"]) != digest(raw["conversation_history"])
    ):
        return False
    if raw.get("record_only") or route_prompt.marked(raw):
        return False
    if "prompt" in raw:
        if not isinstance(raw["prompt"], str) or not raw["prompt"].strip():
            return False
        probe = raw
    else:
        lines = symptom_scope._user_lines(raw)
        if (
            len(lines) != 2
            or not lines[0].startswith("用户反馈：")
            or not lines[1].startswith(symptom_scope.MARKER)
        ):
            return False
        probe = {**raw, "prompt": "\n".join(lines)}
    result = raw.get("result", raw.get("analysis"))
    if not isinstance(result, str) or _WITHDRAWAL.search(probe["prompt"]):
        return False
    try:
        fence = holmes_io.json_fence(result)
    except ValueError:
        return False
    if fence and (
        fence.blocks != 1 or result[fence.end :].strip() or _WITHDRAWAL.search(result[: fence.body_start])
    ):
        return False
    return route_prompt._single_question(probe) and all(
        lines == symptom_scope._user_lines(raw) for lines in symptom_scope.initial_inputs(raw)
    )


def _deletion(ranks, ms, extra):
    # If any endpoint can exceed every mentioned time, collapsing that
    # tail to one sentinel preserves all observations. Decline to present
    # a finite answer in that case. Never force an arbitrary tail cap.
    largest = max(180, ms, *extra, *(int(ranks[key]) for key in rank_removal.METRICS))
    bounds = rank_removal.solve(ranks, ms, extra_orders=extra, cap=largest + 1)
    if bounds is None or any(hi is None or hi > largest for _, hi in bounds.values()):
        return None
    # Removing a checkout strictly below the historical upper median:
    # odd k leaves the original center and its successor as the new
    # middle pair. Even k leaves only the original upper center.
    old = int(ranks["checkout_p50_ms"])
    after = bounds["checkout_p50_ms"]
    current = [(old + t) / 2 for t in after] if ranks["orders"] % 2 else after.copy()
    return {"historical": bounds, "arithmetic_checkout_p50_ms": current}


def inspect(raw, timing):
    """Only call on a locally reconstructed failure_timing.inspect result."""
    if not timing or not timing.get("draft") or not _initial(raw):
        return None
    stats = symptom_scope.monitor(raw)
    if not stats:
        return None
    bad = timing["failed"]
    common = {
        "version": 1,
        "claim": timing["draft"]["field"],
        "report_turn": timing["draft"]["report_turn"],
        "failed_call": bad["call"],
        "failure_visible": bad["visible_from"],
        "failed_requests": bad["count"],
        "failure_path": timing["path"],
    }
    if timing["kind"] == "http_500_burst" and stats["http_5xx"] == 0:
        return {**common, "kind": "outside_count", "possible_500_members": 0}
    if (
        timing["kind"] != "card_rejection"
        or bad["count"] != 1
        or not stats["http_5xx"] == stats["failed"] == stats["card_refusals"] == 1
        or not 2 <= stats["orders"] <= stats["requests"] <= 10000
    ):
        return None
    ranks = population_ranks.read(raw)
    ms = bad["min_ms"]
    if (
        not ranks
        or not ranks.get("legacy_possible")
        or ranks.get("current_template")
        or type(ms) is not int
        or ms != bad["max_ms"]
        or ms < 0
        or ranks["checkout_p50_ms"] is None
        or ms >= ranks["checkout_p50_ms"]
    ):
        return None
    # Only the canonical historical text supports this integer-rank model.
    shown = {
        "seconds": stats["seconds"],
        "requests": stats["requests"],
        "slow_180ms": stats["slow"],
        "share_slow": round(stats["slow"] / stats["requests"], 3),
        "http_500": stats["http_5xx"],
        "checkout_attempts": stats["orders"],
        "checkout_failed": stats["failed"],
        "card_rejected": stats["card_refusals"],
        **{key: int(ranks[key]) for key in rank_removal.METRICS},
    }
    line = symptom_scope.MARKER + remediate.describe(shown, checkout=True)
    if line not in symptom_scope._user_lines(raw):
        return None
    result = _deletion(ranks, ms, ())
    if result is None:
        return None
    n, k, s = stats["requests"], stats["orders"], stats["slow"]
    after = s - int(ms >= 180)
    view = {
        **common,
        "kind": "conditional_card",
        "removed_ms": ms,
        "before": {key: int(ranks[key]) for key in rank_removal.METRICS},
        "requests": [n, n - 1],
        "orders": [k, k - 1],
        "slow": [s, after],
        "display_pct": [f"{round(s / n, 3):.1%}", f"{round(after / (n - 1), 3):.1%}"],
        "if_included": result,
    }
    good = timing["checkout"]
    if good["count"] == 1 and good["min_ms"] == good["max_ms"] and len(good["pages"]) == 1:
        page = good["pages"][0]
        elapsed = good["min_ms"]
        narrowed = _deletion(ranks, ms, (elapsed,))
        if narrowed is not None:
            view["if_both_included"] = {
                "success_ms": elapsed,
                "call": page["call"],
                "visible_from": page["visible_from"],
                **narrowed,
            }
    return view


def _span(pair):
    lo, hi = (str(int(t)) if int(t) == t else str(t) for t in pair)
    return lo if lo == hi else f"{lo} 至 {hi}"


def markdown(view):
    if not view:
        return ""
    intro = (
        f"第 {view['report_turn']} 轮提交的报告中，`{view['claim']}` 字段将延迟贡献写为零。"
        f"调用 #{view['failed_call']} 的失败记录从第 {view['failure_visible']} 轮可见。"
    )
    if view["kind"] == "outside_count":
        return (
            "## 这些失败请求有没有直接计入监控\n\n"
            + intro
            + f"摘要计入的 5xx 为 0。因此这 {view['failed_requests']} 笔返回 500 的请求不可能直接计入该统计。"
            "这只排除了样本重合，无法确定具体遗漏原因、排队影响或是否存在共同故障。\n"
        )
    before, after = view["before"], view["if_included"]
    lines = [
        "## 单独去掉拒卡请求，统计值会怎样变化",
        "",
        intro,
        "",
        (
            "旧摘要在拒卡说明里写了 400，匹配的前端完成行返回 500。"
            f"假定这笔 {view['removed_ms']} 毫秒的拒卡就是摘要中的唯一失败下单。"
            "仅从样本移除该笔，保持其余耗时不变。若该笔原本未计入，则从这批样本里没有可移除的对应请求。"
        ),
        "",
        "| 指标 | 原摘要 | 移除一笔后 |",
        "|---|---:|---:|",
    ]
    for name, key in (
        ("全部请求", "requests"),
        ("下单尝试", "orders"),
        ("慢请求", "slow"),
        ("慢请求占比（原显示精度）", "display_pct"),
    ):
        left, right = view[key]
        lines.append(f"| {name} | {left} | {right} |")
    for label, key in zip(
        ("整体 P50", "整体 P90", "整体 P99", "下单上中位数"), rank_removal.METRICS, strict=True
    ):
        lines.append(f"| {label}（毫秒） | {before[key]} | {_span(after['historical'][key])} |")
    lines += [
        "",
        f"改用当前的下单中位数算法，移除后的范围为 {_span(after['arithmetic_checkout_p50_ms'])} 毫秒。",
    ]
    if extra := view.get("if_both_included"):
        lines += [
            "",
            (
                f"如果再假定调用 #{extra['call']} 中 {extra['success_ms']} 毫秒的成功下单也来自这批请求"
                f"（第 {extra['visible_from']} 轮可见），移除后的下单上中位数为 "
                f"{_span(extra['historical']['checkout_p50_ms'])} 毫秒，现行中位数为 "
                f"{_span(extra['arithmetic_checkout_p50_ms'])} 毫秒。"
            ),
        ]
    lines += [
        "",
        (
            "只按整数毫秒和历史分位算法逐项计算。各项端点可能对应不同的请求分布。"
            "日志无法确认样本归属。移除记录不能模拟消除故障后的排队或其他请求的耗时变化，也不能证明服务对延迟的因果贡献。"
        ),
    ]
    return "\n".join(lines) + "\n"
