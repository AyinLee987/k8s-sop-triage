"""Can all distinct, visible frontend completions fit the initial user-side summary?"""

from __future__ import annotations

from collections import Counter
from itertools import groupby

from triage import population_ranks
from triage.frontend_failures import visible_log_pages
from triage.population_bound import GROUPS, bound
from triage.request_sample import category, page_completions
from triage.symptom_scope import monitor_bounds

_LABELS = {
    "total": "全部请求",
    "slow": "慢请求",
    "fast": "不足 180 毫秒的请求",
    "errors": "返回 5xx 的请求",
    "other_5xx": "下单以外返回 5xx 的请求",
    "slow_orders": "慢下单",
    "fast_orders": "不足 180 毫秒的下单",
    "orders": "下单",
    "order_ok": "返回 2xx 的下单",
    "order_5xx": "返回 5xx 的下单",
    "slow_order_ok": "返回 2xx 的慢下单",
    "other": "下单以外的请求",
}


def _pages(record, events):
    """Use only pages already visible. Retract an ID after a contradictory completion."""
    seen = {}
    for event, body, _ in sorted(
        visible_log_pages(record, events, ("frontend",)), key=lambda p: (p[0]["visible_from"], p[0]["call"])
    ):
        delta = Counter()
        for req, item in page_completions(record, event, body):
            identity = event["target"], item
            if req not in seen:
                if group := category(item):
                    seen[req] = identity
                    delta[group, item.ms] += 1
                else:
                    seen[req] = None
            elif seen[req] is not None and seen[req] != identity:
                old = seen[req][1]
                delta[category(old), old.ms] -= 1
                seen[req] = None
        if delta:  # a retraction and a new observation in the same bucket can cancel
            yield event["visible_from"], event["call"], delta


def _excess(counts, stats, checkout):
    """Give a short proof using at most two disjoint categories, where possible."""
    n, k, s, f, h = (stats[k] for k in ("requests", "orders", "slow", "failed", "http_5xx"))
    low, high = checkout
    ok, bad, other, errors = (counts[k] for k in GROUPS)
    other_room = n - k - stats.get("page_4xx", 0)
    # Each category covers a subset of GROUPS. Only combine separate subsets.
    tests = {
        "order_ok": (sum(ok), k - f, {0}),
        "order_5xx": (sum(bad), min(h, f), {1}),
        "orders": (sum(ok) + sum(bad), k, {0, 1}),
        "other_5xx": (sum(errors), min(other_room, h - stats["card_refusals"]), {3}),
        "errors": (sum(bad) + sum(errors), h, {1, 3}),
        "slow": (sum(pair[0] for pair in counts.values()), s, set(range(4))),
        "fast": (sum(pair[1] for pair in counts.values()), n - s, set(range(4))),
        "slow_order_ok": (ok[0], min(high, k - f), {0}),
        "slow_orders": (ok[0] + bad[0], high, {0, 1}),
        "fast_orders": (ok[1] + bad[1], k - low, {0, 1}),
        "other": (sum(other) + sum(errors), n - k, {2, 3}),
        "total": (sum(sum(pair) for pair in counts.values()), n, set(range(4))),
    }
    excess = {k: a - b for k, (a, b, _) in tests.items() if a > b}
    choices = [(k,) for k in excess]
    choices.extend((i, j) for i in excess for j in excess if i < j and tests[i][2].isdisjoint(tests[j][2]))
    proof = max(choices, key=lambda keys: sum(excess[k] for k in keys), default=())
    return [
        {"kind": k, "count": tests[k][0], "capacity": tests[k][1], "excess": excess[k]}
        for k in sorted(proof, key=lambda k: -excess[k])
    ]


def _summary(tally, stats, checkout, ranks):
    counts = {k: [0, 0] for k in GROUPS}
    for (group, ms), number in tally.items():
        counts[group][int(ms < 180)] += number
    counts = {k: tuple(pair) for k, pair in counts.items()}
    outside = bound(stats, counts, checkout_slow=checkout)
    rank_view = population_ranks.bound(ranks, ((g.startswith("order_"), ms) for g, ms in tally.elements()))
    # These checks can describe the very same requests. Use only the stronger guarantee.
    return {
        "count": sum(tally.values()),
        "count_min": outside,
        "ranks": rank_view,
        "unmatched_min": max(outside, rank_view["unmatched_min"] if rank_view else 0),
        "excess": _excess(counts, stats, checkout),
    }


def inspect(record, trace):
    """Report a count conflict, never an individual out-of-window request or an erroneous diagnosis."""
    if trace.get("state") == "record_only" or any(
        f["code"] in ("run_error", "incomplete_trace") for f in trace["findings"]
    ):
        return None
    bounds = monitor_bounds(record)
    if not bounds:
        return None
    stats, checkout = bounds
    ranks = population_ranks.read(record)
    tally = Counter()
    history = []
    for turn, pages in groupby(_pages(record, trace["events"]), key=lambda part: part[0]):
        calls = []
        for _, call, delta in pages:
            calls.append(call)
            tally.update(delta)
        history.append({"visible_from": turn, "calls": calls, **_summary(tally, stats, checkout, ranks)})
    if not history or not history[-1]["unmatched_min"]:
        return None
    first = next(x for x in history if x["unmatched_min"])
    return {
        "version": 1,
        "first_visible": first["visible_from"],
        "unmatched_min": history[-1]["unmatched_min"],
        "count": history[-1]["count"],
        "history": history,
    }


def _evidence(item):
    parts = [f"{_LABELS[r['kind']]}共 {r['count']} 笔，摘要最多容纳 {r['capacity']} 笔" for r in item["excess"]]
    if item["unmatched_min"] > item["count_min"]:
        parts.append(population_ranks.markdown(item["ranks"]).rstrip("。"))
    elif sum(x["excess"] for x in item["excess"]) < item["unmatched_min"]:
        parts.append("还需同时满足下单数、失败数和耗时分布的限制")
    return "。".join(parts)


def markdown(view):
    history = view["history"]
    first = next(x for x in history if x["unmatched_min"])
    sources = "、".join(f"#{call}" for call in first["calls"])
    lines = [
        "## 日志与监控摘要的覆盖范围",
        "",
        f"第 {first['visible_from']} 轮看到调用 {sources} 的返回时，累计计数首次超出摘要范围。{_evidence(first)}。",
    ]
    if first is not history[-1]:
        lines.extend(["", f"到第 {history[-1]['visible_from']} 轮，{_evidence(history[-1])}。"])
    lines.extend(
        [
            f"按同一统计口径，已去重的 {view['count']} 条前端完成记录中，至少 {view['unmatched_min']} 条无法纳入这份摘要。",
            "",
            "请核对监控起止时间、采集范围和过滤条件，再比较比例。计数通常无法确定具体是哪几条，也不能据此断定某项归因错误。",
        ]
    )
    return "\n".join(lines) + "\n"
