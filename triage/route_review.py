"""Decisions supported by the original user-visible route table alone."""

from __future__ import annotations

from triage import checkout_cross, cross_edit, holmes_io, route_prompt, route_snapshot
from triage.trajectory import parse_report

_VERDICT = {"yes": "支持", "no": "有反例", "unknown": "无法确认"}


def _facts(stats, rows):
    checkout = rows["POST /cart/checkout"]
    strict = route_snapshot.above_180(stats, rows)
    return {
        "requests": stats["requests"],
        "orders": checkout["n"],
        "slow": stats["slow_180ms"],
        "slow_orders": checkout["ge180"],
        "slow_5xx": sum(row["ge180_5xx"] for row in rows.values()),
        "gt_orders": list(strict["checkout"]),
        "gt_others": list(strict["other"]),
    }


def _compact_facts(stats, count):
    strict = route_snapshot.compact_bounds(stats, count)
    return {
        "source": route_prompt.COMPACT_MODE,
        "requests": stats["requests"],
        "orders": stats["checkout_attempts"],
        "slow": stats["slow_180ms"],
        "slow_orders": count,
        "gt_orders": list(strict["checkout"]),
        "gt_others": list(strict["other"]),
    }


def _strict_total(facts):
    low, high = (a + b for a, b in zip(facts["gt_orders"], facts["gt_others"], strict=True))
    return low if low == high else None


def _clear_context(record, report, facts):
    # A prefix might quote or withdraw the entire JSON block. The diagnosis
    # parser can still grade the block, but cannot resolve the qualification.
    result = record.get("result")
    if not isinstance(result, str):
        return False
    text = result.strip()
    try:
        span = holmes_io.json_fence(text)
    except ValueError:
        return False
    if span and (span.blocks != 1 or not text.startswith(chr(96) * 3)):
        return False
    return cross_edit._independent(
        report, facts["requests"], facts["orders"], facts["slow"], qualified=True, strict=_strict_total(facts)
    )


def _claim(text, facts):
    n, k, slow = facts["requests"], facts["orders"], facts["slow"]
    match = checkout_cross._assertion(text, n, k, slow)
    if not match and (strict := _strict_total(facts)) is not None:
        alternate = checkout_cross._assertion(text, n, k, strict)
        if alternate and alternate[1] == "gt":
            match = alternate
    if not match:
        return None
    # A matching fraction or a statement about the threshold alone could
    # refer to another tool sample rather than this particular monitor poll.
    sentence = checkout_cross._count_clause("".join(text.split()).removesuffix("。"))
    scope = checkout_cross._ANCHOR.match(sentence)["scope"]
    if not scope or "口径" in scope or not any(word in scope for word in ("本次", "这次", "本轮", "当前")):
        return None
    kind, op = match
    g = facts["slow_orders"]
    lower, upper = facts["gt_orders"]
    other_low, other_high = facts["gt_others"]
    if kind == "only_checkout":
        if op == "gt":
            denominator = [lower + other_low, upper + other_high]
            # An explicit numerator needs its own support, including when the
            # displayed inclusive threshold could have admitted extra rows.
            if any(checkout_cross._assertion(text, n, k, d) != match for d in denominator):
                return None
            counters = [other_low, other_high]
        else:
            denominator, counters = [slow, slow], [slow - g, slow - g]
        robust = min(other_low, slow - g)
    else:
        denominator = [k, k]
        counters = [k - upper, k - lower] if op == "gt" else [k - g, k - g]
        robust = k - g
    decision = "unknown"
    if counters[0]:
        decision = "no"
    elif denominator[0] and not counters[1]:
        decision = "yes"
    return {
        "kind": kind,
        "threshold": op,
        "total": denominator,
        "exceptions": counters,
        "decision": decision,
        "both_thresholds_refuted": bool(robust),
    }


def _checks(record, report, facts):
    checks = []
    if _clear_context(record, report, facts):
        for field, text in checkout_cross._statements(report):
            if item := _claim(text, facts):
                checks.append({"field": field, **item})
    return checks


def private_claims(record, report, stats, matrix):
    """Use the same scope checks when the private poll alone can supply the exact counts."""
    _, equal, greater = matrix["checkout"]
    other = matrix["other"][2]
    facts = {
        "requests": stats["requests"],
        "orders": stats["checkout_attempts"],
        "slow": stats["slow_180ms"],
        "slow_orders": equal + greater,
        "gt_orders": [greater, greater],
        "gt_others": [other, other],
    }
    return {row["field"]: (row["kind"], row["threshold"]) for row in _checks(record, report, facts)}


def inspect(record, trace):
    """The report can fail at the submission turn even if no log page was necessary."""
    if trace.get("state") not in ("review", "no_flags"):
        return None
    stats = record.get("before")
    if rows := route_prompt.exposed(record, stats):
        facts = _facts(stats, rows)
    elif (count := route_prompt.exposed_compact(record, stats)) is not None:
        facts = _compact_facts(stats, count)
    else:
        return None
    if not (report := parse_report(record)):
        return None
    checks = _checks(record, report, facts)
    return {"version": 1, "visible_from": 1, "report_turn": trace["turns"], "facts": facts, "checks": checks}


def propose(report, view):
    """Only replace standalone exact statements in explanations. Reuse all private edit guards."""
    facts = view["facts"]
    n, k, s = facts["requests"], facts["orders"], facts["slow"]
    strict = _strict_total(facts)
    exact = s - strict if strict is not None else None
    texts = dict(checkout_cross._statements(report))
    changes = []
    for row in view["checks"]:
        field = row["field"]
        if (
            row["decision"] != "no"
            or not row["both_thresholds_refuted"]
            or row["threshold"] not in ("ge", "gt")
            or row["exceptions"][0] != row["exceptions"][1]
            or row["total"][0] != row["total"][1]
            or (field != "explanation" and not field.endswith(".explains"))
        ):
            continue
        item = {
            "kind": row["kind"],
            "threshold": row["threshold"],
            "denominator": row["total"][0],
            "counterexamples": row["exceptions"][0],
            "boundary_only": False,
        }
        compact = facts.get("source") == route_prompt.COMPACT_MODE
        if edit := cross_edit._edit(field, texts[field], item, n, k, s, exact, public=True, compact=compact):
            changes.append(edit)
    return changes


def _range(pair):
    return str(pair[0]) if pair[0] == pair[1] else f"{pair[0]} 至 {pair[1]}"


def markdown(view):
    if not view:
        return ""
    f = view["facts"]
    compact = f.get("source") == route_prompt.COMPACT_MODE
    overlap = (
        "首轮只补充了慢下单数，未展示各路由的错误交叉计数。"
        if compact
        else f"全部慢请求中有 {f['slow_5xx']} 笔返回 5xx。"
    )
    basis = "慢下单数、下单中位数和总体分位数" if compact else "各接口耗时、阈值计数、下单中位数和总体分位数"
    origin = "摘要和慢下单统计" if compact else "表里可见的数据"
    lines = [
        "## 首轮就能核对哪些下单结论",
        "",
        (
            f"初始消息列出 {f['requests']} 笔请求，其中 {f['orders']} 笔下单。耗时 ≥180 毫秒的 {f['slow']} 笔中，"
            f"{f['slow_orders']} 笔为下单，{f['slow'] - f['slow_orders']} 笔来自其他接口。"
            f"{overlap}"
        ),
        "",
        (
            f"若改用严格大于 180 毫秒，下单有 {_range(f['gt_orders'])} 笔，其他接口有 {_range(f['gt_others'])} 笔。"
            f"取值范围受{basis}约束。不能把恰好 180 毫秒的请求计入严格大于。"
        ),
        "",
    ]
    if not view["checks"]:
        lines.append("没有识别到能按本批监控口径直接核对的全称断言。")
    for item in view["checks"]:
        subject = "慢请求全是下单" if item["kind"] == "only_checkout" else "下单请求全部慢"
        limit = {"gt": ">180", "ge": "≥180", "monitor": "≥180"}[item["threshold"]]
        scope = "若按监控定义，" if item["threshold"] == "monitor" else ""
        lines.append(
            f"- 第 {view['report_turn']} 轮的 `{item['field']}` 认为“{subject}”。{scope}按耗时 {limit} 毫秒统计，"
            f"相关请求 {_range(item['total'])} 笔，反例 {_range(item['exceptions'])} 笔。"
            f"核对结果为“{_VERDICT[item['decision']]}”。"
        )
    lines.extend(
        [
            "",
            f"仅核对首轮{origin}。没有可比较请求时保留未知。此处不推断服务根因、订单内容或模型的思考过程。",
        ]
    )
    return "\n".join(lines) + "\n"
