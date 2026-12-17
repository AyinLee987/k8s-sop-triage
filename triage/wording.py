"""Local wording suggestions, never a runnable plan or an edit to a graded report."""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    checkout_cross,
    cross_edit,
    latency_edit,
    log_coverage,
    redirect_review,
    reported_series,
    route_prompt,
    route_review,
    series_edit,
    visible_claims,
    visible_failures,
)
from triage.reviewer import digest
from triage.trajectory import parse_report, review

# Accept a single standalone fragment and no competing log qualifiers.
_LOG = re.compile(
    r"(?:^|(?<=[，,、；;。]))[ \t]*"
    r"(?P<claim>日志(?:中)?(?:无|没有)(?:错误|异常|报错)|无(?:错误|异常|报错)日志)"
    r"(?=[ \t]*(?:[，,；;。.]|$))"
)
# A clean-log requirement is not an observation. Only accept standalone
# statements or observations adjacent to ordinary resource/timing evidence.
_LOG_QUALIFIER = re.compile(
    r"条件|要求|规则|标准|检查项|目标|方可|才可|即可|才能|否则|前提|只要|如果|一旦|若|当且仅当|"
    r"确认后|通过后|排除|所以|因此|据此|应该|必须|务必|需要|处置|操作|执行|告警|恢复|修复|回滚|"
    r"重试|重启服务|撤销|撤回|上次|上轮|上个|此前|之前|历史|上一|另一|举例|示例|原文|转述|"
    r"不实|矛盾|有误|存疑|无关|作废|不成立|推翻|不可信|没有依据|不可靠|待确认|假如|意味着|"
    r"上线|则|必要|允许|建议|关闭|解除|放行|前者|以上|上述|不符|不算|"
    r"猜测|推测|假说|前提|期间|阶段|当时|之后|以后|以前|凌晨|上午|下午|昨[晚天]|"
    r"时段|时刻|\d{1,2}[:：点]|[前后时](?=[ \t，,、；;。.]|$)|"
    r"[\r\n<>]|=>|→\s*(?:执行|通过)|\b(?:if|when|then|or|must|unless|require|ignore)\b",
    re.IGNORECASE,
)
_METRIC = re.compile(
    r"(?:pod|cpu|cfs|service|restarts?|内存|限流|无重启|就绪|耗时|响应时间|延迟|时延|"
    r"无下游调用|下游调用|调用耗时|调用拖慢|响应正常|波动|request\s*[0-9]+m|[0-9]\s*(?:ms|毫秒))",
    re.IGNORECASE,
)


def _observations(text, start, end):
    if _LOG_QUALIFIER.search(text):
        return False
    before, after = (part.strip(" \t，,、；;。.") for part in (text[:start], text[end:]))
    # A restriction in the last clause matters even after valid observations.
    clauses = (s.strip() for side in (before, after) for s in re.split("[，,、；;。]", side))
    return all(not clause or _METRIC.search(clause) for clause in clauses)


_ALLOWED = {
    "visible_log_conflict": re.compile(r"not_causes\.[0-9]+\.why"),
    "log_limits": re.compile(r"not_causes\.[0-9]+\.why"),
    "latency_contribution": re.compile(r"root_causes\.[0-9]+\.explains"),
    "cart_redirect": re.compile(r"root_causes\.[0-9]+\.explains"),
    "series_median": re.compile(r"root_causes\.[0-9]+\.explains"),
    "checkout_counts": re.compile(r"(?:explanation|root_causes\.[0-9]+\.explains)"),
}
_TITLES = {"latency_contribution": "延迟贡献的证据范围", "visible_log_conflict": "日志里已有反例", "log_limits": "日志展示范围", "series_median": "清单中位数", "checkout_counts": "监控交叉计数", "cart_redirect": "加购后的页面顺序"}


def _log_edits(report, trace, view):
    for item in view["items"]:
        if fact := item.get("counterexample"):
            path = item["claim"] + ".why"
            span = visible_claims.denial(_value(report, path))
            if span and all(fact.get(k) == v for k, v in span.items()):
                yield {
                    "code": "visible_log_conflict",
                    "field": path,
                    "start": span["start"],
                    "end": span["end"],
                    "replacement": visible_claims.statement(fact) + "，与本次故障的关系待核实",
                    "basis": "coverage",
                    "calls": [fact["call"]],
                    "citation": visible_failures.location(fact),
                }
            continue
        # A narrower statement is warranted here only when every visible,
        # successful application log page for that service omitted lines.
        success = {
            ev["call"]
            for ev in trace["events"]
            if ev.get("service") == item["service"]
            and ev["tool"] == "fetch_pod_logs"
            and ev["status"] == "success"
        }
        pages = item["pages"]
        if not pages or success != {p["call"] for p in pages} or any(not p["omitted"] for p in pages):
            continue
        path = item["claim"] + ".why"
        text = _value(report, path)
        matches = list(_LOG.finditer(text))
        if len(matches) != 1 or text.count("日志") != 1:
            continue
        start, end = matches[0].span("claim")
        if not _observations(text, start, end):
            continue
        yield {
            "code": "log_limits",
            "field": path,
            "start": start,
            "end": end,
            "replacement": "日志展示不全（未展示的行中是否有报错仍待核实）",
            "basis": "coverage",
            "calls": [page["call"] for page in pages],
        }


def _value(report, field):
    if field == "explanation":
        return report[field]
    section, index, key = field.split(".")
    return report[section][int(index)][key]


def plan(raw, trace, series, coverage, cross, *, matrix=None, route_conflict=False):
    """Build a private draft from the same local checks as the review folder."""
    if trace.get("state") not in ("review", "no_flags") or raw.get("record_only"):
        return None
    redirect = redirect_review.inspect(raw, trace)
    routes = route_review.inspect(raw, trace)
    if not (report := parse_report(raw)):
        return None
    changes = []
    if not route_conflict and (latency := latency_edit.propose(raw, trace, report)):
        changes.append(latency)
    if redirect:
        changes.append(redirect_review.propose(redirect))
    if series:
        changes.extend(series_edit.propose(report, series))
    if coverage:
        changes.extend(_log_edits(report, trace, coverage))
    # If the initial user message suffices, credit it once. A conflicting private
    # matrix cannot be combined with that message or authorize another edit.
    if not route_conflict and (matrix is None or route_prompt.compatible(raw, raw.get("before"), matrix)):
        public = route_review.propose(report, routes) if routes else []
        changes.extend(public)
        if cross and matrix:
            qualified = route_prompt.marked(raw)
            if qualified:
                cross = checkout_cross.inspect(raw, trace, matrix)
            for edit in cross_edit.propose(report, cross, qualified=qualified):
                if not any(item["field"] == edit["field"] for item in public):
                    changes.append({**edit, "matrix_digest": digest(matrix)})

    # Never stack two independent rewrites on the same source field.
    counts = Counter(edit["field"] for edit in changes)
    edits = []
    for edit in changes:
        field = edit["field"]
        if counts[field] != 1 or not _ALLOWED[edit["code"]].fullmatch(field):
            continue
        before = _value(report, field)
        start, end = edit["start"], edit["end"]
        if not isinstance(before, str) or not 0 <= start < end <= len(before):
            continue
        after = before[:start] + edit["replacement"] + before[end:]
        if before == after:
            continue
        edits.append({**edit, "before_digest": digest(before), "after_digest": digest(after)})
    if not edits:
        return None
    return {
        "version": 1,
        "record_digest": digest(raw),
        "report_turn": trace["turns"],
        "edits": sorted(edits, key=lambda e: e["field"]),
    }


def preview(raw, supplied, *, matrix=None, route_conflict=False):
    """Re-run all evidence checks. Use fresh, local constants only. No returned value is a diagnosis."""
    trace = review(raw)
    expected = plan(
        raw,
        trace,
        reported_series.inspect(raw, trace),
        log_coverage.inspect(raw, trace),
        checkout_cross.inspect(raw, trace, matrix) if matrix else None,
        matrix=matrix,
        route_conflict=route_conflict,
    )
    if expected is None and supplied is None:
        return None
    if not expected or digest(supplied) != digest(expected):
        raise ValueError("draft does not match source and evidence")
    report = parse_report(raw)
    changes = []
    for edit in expected["edits"]:
        original = _value(report, edit["field"])
        start, end = edit["start"], edit["end"]
        draft = original[:start] + edit["replacement"] + original[end:]
        changes.append(
            {
                "field": edit["field"],
                "before": original,
                "after": draft,
                "removed": original[start:end],
                "inserted": edit["replacement"],
            }
        )
    return {"version": 1, "record_digest": expected["record_digest"], "fields": changes}


def markdown(view):
    if not view:
        return ""
    lines = [
        "## 可预览的文字修订",
        "",
        f"对应第 {view['report_turn']} 轮的最终诊断。只替换下列字段的局部文字，未改动原报告。",
        "",
    ]
    for edit in view["edits"]:
        code = edit["code"]
        if code == "latency_contribution":
            records = "、".join(f"#{i}" for i in edit["calls"])
            basis = (
                "初始监控摘要与调用 " + records
                + f" 的前端完成记录，至第 {edit['visible_from']} 轮可见。"
                + ("拒卡与摘要是否逐笔对应仍待核对" if edit["basis"] in ("conditional_card", "current_card")
                   else "仅凭摘要中没有 5xx，无法确定这些请求发生的时段")
            )
        elif code == "series_median":
            basis = f"复算 `{edit['basis']}` 的完整清单"
        elif code == "visible_log_conflict":
            basis = f"调用 #{edit['calls'][0]} 的{edit['citation']}"
        elif code == "cart_redirect":
            basis = "调用 " + "、".join(f"#{i}" for i in edit["calls"]) + " 的前端请求顺序和压测表"
        elif code == "checkout_counts":
            basis = {
                "prompt.routes": "第一轮用户消息中已展示的路由表",
                "prompt.slow_orders": "第一轮用户消息中已展示的慢下单数和监控摘要",
                "sample.matrix": "事后取得的同轮监控交叉表，调查时未必能看到",
            }[edit["basis"]]
        else:
            basis = "有省略行的查询 " + "、".join(f"#{i}" for i in edit["calls"])
        suggestion = edit["replacement"]
        if code == "latency_contribution" and suggestion.startswith("。"):
            lead = "保留前文，用句号断开，后接"
            suggestion = suggestion[1:]
        else:
            lead = "建议写为"
        stop = "" if suggestion.endswith("。") else "。"
        lines.extend(
            [
                f"- **{_TITLES[code]}** · `{edit['field']}`。依据为{basis}。",
                f"  {lead}“{suggestion}”{stop}",
            ]
        )
    lines.extend(
        [
            "",
            "核实上下文后再决定是否采纳。修订不会改变根因归属、置信度、操作权限或历史评分。",
        ]
    )
    return "\n".join(lines) + "\n"
