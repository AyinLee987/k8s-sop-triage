"""Review a zero-contribution statement against visible symptoms before a final answer.

No saved tool records, later replies, scores or service diagnosis. A log
example can motivate a question, never establish a monitoring-window match.
"""

from __future__ import annotations

from triage import (
    card_refusal,
    cart_burst,
    cart_claim,
    cart_request_review,
    claim_focus,
    claim_subject,
    dispatch_review,
    latency_context,
    latency_filters,
    population_ranks,
    symptom_scope,
    tool_coach,
    trajectory,
)
from triage import visible_failures as vf
from triage.log_time import timestamp_ns


def _observations(history, *, include_groups=False, verify_rows=False, completion_times=None,
                  one_card_per_page=False):
    arrivals = tool_coach._arrivals(history, latest_only=False)
    pages, facts, conflicts = cart_request_review._read_pages(arrivals, verify_rows=verify_rows)
    if conflicts:
        return []
    found = {}
    for pos, page, counts in pages:
        keys = {v[vf._DONE]: k for k, v in page.items() if vf._DONE in v}
        if completion_times is not None:
            for line, key in keys.items():
                completion_times[pos["issued"], line] = facts[key, vf._DONE].get("timestamp")
        for item in vf._observations(page, facts, conflicts):
            if (item.method, item.path, item.status) != ("POST", "/cart/checkout", 500):
                continue
            if (
                item.error_line is None
                or item.error_line >= item.completion_line
                or not card_refusal.reason_matches(item.reason)
            ):
                continue
            # A running incident needs a usable page, not a unique count.
            # Keep one example per page until its original selection is checked.
            # Submission still groups by request across overlapping pages.
            found.setdefault(
                pos["issued"] if one_card_per_page else keys[item.completion_line],
                {
                    **pos,
                    "kind": "card_rejection",
                    "path": item.path,
                    "count": 1,
                    "shown": counts["shown"],
                    "omitted": counts["available"] - counts["shown"],
                    "error_line": item.error_line,
                    "completion_lines": [item.completion_line],
                },
            )
    if one_card_per_page:
        return list(found.values())
    bursts = cart_burst._groups(pages, facts, conflicts) or []
    return [
        *found.values(),
        *(
            {k: v for k, v in row.items() if include_groups or k != "groups"}
            | {"path": "/cart", "kind": "http_500_burst"}
            for row in bursts
        ),
    ]


def review(history, pending, *, context_notice=False):
    """Return only matched line positions and lower bounds, never a deletion or verdict."""
    try:
        record = {"messages": [*history, pending]}
        if symptom_scope._slow_complaint(record):
            return _match(
                history, pending, population_ranks.checked_counts(record), context_notice=context_notice
            )
    except cart_request_review._INVALID:
        return None
    return None


def _match(history, pending, stats, *, context_notice=False):
    """The caller independently verifies either the initial complaint or a receiver observation."""
    try:
        if not history or history[-1]["role"] != "tool":
            return None
        messages = [*history, pending]
        turn, _ = dispatch_review._inventory(messages)
        report = cart_claim._report(pending)
        if not report or not stats:
            return None
        claims = report["root_causes"]
        if not any(r.get("role") == "primary" and r["object"].strip() for r in claims):
            return None
        completion_times = {}
        observations = _observations(history, completion_times=completion_times)
        hits = [
            (n, item, e)
            for n, item in enumerate(claims)
            if (e := symptom_scope._classify(item, stats, observations))
        ]
        if len(hits) != 1:
            return None
        index, item, ev = hits[0]
        if ev["kind"] == "http_500_burst" and not symptom_scope._completion_second(
            item["explains"],
            (timestamp_ns(completion_times[ev["issued"], line]) for line in ev["completion_lines"]),
            ev["count"],
        ):
            return None
        context = latency_context.context(pending["content"], report, index)
        names = trajectory.services(item["object"])
        method = "POST" if ev["kind"] == "card_rejection" else "GET"
        remaining = {**item, "explains": symptom_scope.ZERO.sub("", item["explains"])}
        if (
            len(names) != 1
            or names[0] not in claim_focus._NAMES[method, ev["path"]]
            or claim_subject.resolution(item["object"], set()) not in ("literal", "qualified")
            or claim_focus._conflict(report, index, names[0])
            or latency_context.ambiguous(remaining, method, ev["path"])
        ):
            return None
        if context == "withdrawn":
            if context_notice:
                return {"version": 1, "state": "check_preamble", "turn": turn}
            return None
        if not latency_filters.source(history, ev):
            return None
        # Concurrent tools can arrive in another order. Retain both
        # coordinates without disclosing the underlying provider id.
        calls = [r for m in history for r in m.get("tool_calls") or ()]
        replies = [m["tool_call_id"] for m in history if m["role"] == "tool"]
        returned = replies.index(calls[ev["issued"] - 1]["id"]) + 1
        limits = {
            k: stats[k]
            for k in (
                "slow",
                "http_5xx",
                "slow_without_http_5xx_min",
                "slow_outside_checkout_min",
                "slow_checkout_not_failed_min",
            )
        }
        return {
            "version": 1,
            "state": "verify_scope",
            "turn": turn,
            "field": f"root_causes.{index}.explains",
            "reported_service": names[0],
            "source": {**ev, "returned": returned},
            "measurement": limits,
            **({"qualified": True} if context == "qualified" else {}),
        }
    except cart_request_review._INVALID:
        return None


def evidence(history, check):
    """Expose only positions and counts for the scope question on the submitted field."""
    src, stats = check["source"], check["measurement"]
    note = {
        "turn": check["turn"],
        "field": check["field"],
        "kind": src["kind"],
        "issued": src["issued"],
        "visible_from": src["visible_from"],
        "completion_lines": list(src["completion_lines"]),
        "shown": src["shown"],
        "omitted": src["omitted"],
        "slow": stats["slow"],
        "http_5xx": stats["http_5xx"],
        "slow_without_http_5xx_min": stats["slow_without_http_5xx_min"],
    }
    if src["kind"] == "card_rejection":
        note["error_line"] = src["error_line"]
    else:
        # Request grouping is normally omitted from the review. Match every
        # original coordinate, not just a page with the same number of 500s.
        groups = [
            row["groups"]
            for row in _observations(history, include_groups=True)
            if "groups" in row
            and {k: v for k, v in row.items() if k != "groups"}
            == {k: v for k, v in src.items() if k != "returned"}
        ]
        dispatch_review._require(len(groups) == 1 and sum(g["count"] for g in groups[0]) == src["count"])
        note["unpaired"] = sum(g["count"] for g in groups[0] if g["state"] == "unpaired")
    return note


def markdown(note):
    if not note:
        return ""
    if note.get("state") == "check_preamble":
        label = f"{note['run']} · " if "run" in note else ""
        return f"## {label}核对第 {note['turn']} 轮的答复前言\n\n前言含有撤回或示例说明，未关联失败记录。\n"
    m, src = note["measurement"], note["source"]
    ordinal = int(note["field"].split(".")[1]) + 1
    omitted = f"，另有 {src['omitted']} 行未展示" if src["omitted"] else ""
    title = f"复核报告中关于 {note['reported_service']} 的次要根因"
    if "run" in note:
        title = f"{note['run']} · {title}"
    if src["kind"] == "card_rejection":
        event = f"第 {src['error_line']} 行的拒卡错误和第 {src['completion_lines'][0]} 行的下单 500 属于同一请求。"
    else:
        lines = src["completion_lines"]
        positions = (
            f"{lines[0]} 至 {lines[-1]}"
            if lines[-1] - lines[0] + 1 == len(lines)
            else "、".join(str(i) for i in lines)
        )
        event = f"第 {positions} 行有 {src['count']} 笔 GET /cart 返回 500。完成行不能单独确定故障服务。"
    return "\n".join(
        [
            "## " + title,
            "",
            f"第 {note['turn']} 轮草稿将第 {ordinal} 项根因列为次要原因，`{note['field']}` 又将其延迟贡献写为零。建议把失败现象和慢请求分开核对。",
            "",
            (
                f"前端日志查询按发出顺序排第 {src['issued']}，按返回顺序排第 {src['returned']}，第 {src['visible_from']} 轮起可见。"
                f"本页显示 {src['shown']} 行{omitted}。{event}"
            ),
            "",
            (
                f"监控共记录 {m['slow']} 个慢请求、{m['http_5xx']} 个 5xx。至少 {m['slow_without_http_5xx_min']} 个慢请求没有返回 5xx，"
                f"至少 {m['slow_checkout_not_failed_min']} 笔慢下单没有计为失败。两个下界可能重叠，不能相加。"
            ),
            "",
            latency_context.QUALIFIED
            if note.get("qualified")
            else "还需核对这批日志是否落在监控窗口内，并检查慢请求与失败请求是否有共同依赖。现有材料不能单独证明延迟贡献为零。",
            "",
        ]
    )


_RANK_ADVICE = {
    "same_position": "按摘要中的请求总数，这两个分位数取自同一排序位置。请核对原始耗时和显示值。",
    "out_of_order": "较高分位的耗时反而更低。请核对这两个分位数是否来自同一批请求。",
    "slow_count": "慢请求数与所列分位数不相容。请核对统计窗口、耗时单位及 180 毫秒阈值。",
    "checkout_center": "当前请求分布与下单中位数不相容。请核对下单请求范围和中位数算法。",
}


def monitor_check(history):
    """Point to the single initial complaint, without reproducing its text or guessing a fault."""
    record = {"messages": history}
    if not symptom_scope._slow_complaint(record):
        return None
    issue = population_ranks.conflict(record)
    if issue:
        return {**issue, "advice": _RANK_ADVICE[issue["reason"]]}
    return None
