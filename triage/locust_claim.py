"""Numerical cross-checks for an explicit Locust total in a final answer's visible preamble."""

from __future__ import annotations

import re

from triage import (
    cart_claim,
    decision_context,
    decision_review,
    dispatch_review,
    grading_feedback,
    holmes_io,
    latency_sensitivity,
    locust_pages,
    query_review,
    tool_followup,
    trajectory,
)

_TOTAL = re.compile(
    r"[ \t]*(?:[-*][ \t]+)?Locust[ \t]*(?:累计(?:统计)?|总计)[ \t]*[：:][ \t]*"
    r"([1-9][0-9]{0,8})[ \t]*(?:个[ \t]*)?请求[ \t]*[、，,][ \t]*"
    r"(0|[1-9][0-9]{0,8})[ \t]*(?:个[ \t]*)?失败[ \t]*"
    r"([(（])[ \t]*((?:0|[1-9][0-9]?|100)\.[0-9]{2})%[ \t]*([)）])"
    r"(?:[、，,][ \t]*整体中位(?:数)?[ \t]*[0-9]{1,8}[ \t]*(?:ms|毫秒))?[ \t]*",
    re.IGNORECASE | re.ASCII,
)
_QUOTE = re.compile(
    r"示例|举例|例如|假设|假如|反例|引述|引用|作废|更正|旧报告|[?？]|\b(?:example|suppose|hypothetical)\b",
    re.IGNORECASE,
)


def _statement(pending):
    """One self-contained literal statement. Never borrow a percentage from a nearby clause."""
    if not cart_claim._report(pending):
        return None
    text = decision_context._preamble(pending["content"])
    if (
        not text
        or chr(96) * 3 in text
        or "~~~" in text
        or latency_sensitivity._WITHDRAWAL.search(text)
        or _QUOTE.search(text)
    ):
        return None
    hits = []
    for line, content in enumerate(text.splitlines(), 1):
        if match := _TOTAL.fullmatch(content.partition("。")[0]):
            count, failures, left, percent, right = match.groups()
            if (left, right) not in (("(", ")"), ("（", "）")):
                return None
            hits.append({"line": line, "n": int(count), "failures": int(failures), "percent": percent})
    return hits[0] if len(hits) == 1 else None


def arithmetic(pending, turn):
    """Check only internal consistency, without selecting a source or proposing a correction."""
    try:
        if type(turn) is not int or turn < 1 or not (claim := _statement(pending)):
            return None
        n, failures = claim["n"], claim["failures"]
        hundredths = int(claim["percent"].replace(".", ""))
        if failures > n:
            reason = "count"
        elif hundredths > 10_000 or 2 * abs(10_000 * failures - hundredths * n) > n:
            # Halfway between two hundredths, accept either display, including binary float ties.
            reason = "rate"
        else:
            return None
        return {"turn": turn, "line": claim["line"], "reason": reason}
    except dispatch_review._INVALID:
        return None


def describe(check):
    issue = (
        "失败数超过请求数"
        if check["reason"] == "count"
        else "按失败数除以请求数计算，保留两位小数的百分比与报告不符"
    )
    return (
        f"第 {check['turn']} 轮完整答复第 {check['line']} 行，{issue}。"
        "请对照同一张累计表核实三个数字。仅凭算式无法确定哪项填错。"
    )


def references(raw, trace, view):
    """Show every numerically matching complete table. Never identify an operation or a time window."""
    try:
        if (
            raw.get("record_only")
            or grading_feedback.FIELDS.intersection(raw)
            or trace["state"] not in ("review", "no_flags")
            or not holmes_io.replay_counts_match(raw, trace["turns"])
            or view["report_turn"] != trace["turns"]
            or view["request_linked"] is not False
            or not trajectory.parse_report(raw)
        ):
            return None
        h = holmes_io.history(raw)
        if not h or h[-1].get("content") != raw.get("result", raw.get("analysis")):
            return None
        current = decision_review._unsigned_message(h[-1])
        claim = _statement(current)
        if not claim or not holmes_io._same_json(view["tables"], locust_pages.summaries(raw, trace)):
            return None
        requests, replies = holmes_io.completed_tools(h)
        positions = {key: i for i, key in enumerate(requests, 1)}
        returned = {key: i for i, key in enumerate(replies, 1)}
        hits = []
        for table in view["tables"]:
            total = table["total"]
            if (
                total["n"] != claim["n"]
                or total["failures"] != claim["failures"]
                or f"{total['failures'] / total['n'] * 100:.2f}" != claim["percent"]
            ):
                continue
            archive = table["call"]
            key = raw["tool_calls"][archive - 1]["tool_call_id"]
            params = query_review._object(requests[key]["function"]["arguments"])
            if (
                not 1 <= table["visible_from"] <= trace["turns"]
                or not params
                or not tool_followup._verified(raw, requests, replies, archive, params)
            ):
                return None
            hits.append(
                {
                    "issued": positions[key],
                    "returned": returned[key],
                    "archive": archive,
                    "line": total["line"],
                    "visible_from": table["visible_from"],
                }
            )
        if hits:
            return {"turn": trace["turns"], "report_line": claim["line"], "locations": hits}
    except dispatch_review._INVALID:
        return None
    return None


def markdown(note):
    if not note:
        return ""
    lines = [
        "### 对照报告中的压测累计数",
        "",
        f"第 {note['turn']} 轮完整答复第 {note['report_line']} 行的请求总数、失败数和失败率均与下列总计行相符。",
        "",
    ]
    for row in note["locations"]:
        lines.append(
            f"- 第 {row['visible_from']} 轮起可见，发出 #{row['issued']}，返回 #{row['returned']}，"
            f"归档 #{row['archive']} 第 {row['line']} 行。"
        )
    lines += ["", "只核对这三个数字。无法证明报告实际引用了哪张表，也不能据此判断是否属于告警窗口。", ""]
    return "\n".join(lines)
