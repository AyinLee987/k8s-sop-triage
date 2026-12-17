"""Single-incident local landing page, with no copied transcript or raw proposal."""

from __future__ import annotations

import re

from triage import incident_payment, reported_series, reviewer, wording


def _when(trace, calls):
    parts = []
    for call in sorted(set(calls)):
        event = trace["events"][call - 1]
        first = event["visible_from"]
        seen = f"第 {first} 轮可见" if first and first <= trace["turns"] else "未确认何时可见"
        parts.append(f"#{call}（第 {event['turn']} 轮发起，{seen}）")
    return "、".join(parts)


def _checks(trace):
    findings = trace["findings"]
    if not findings:
        return []
    lines = ["## 仍需核实", ""]
    for item in findings[:3]:
        title, step = reviewer.GUIDE[item["code"]]
        field = f" · `{item['claim']}`" if item["claim"] else ""
        lines.append(f"- **{title}**{field}。{step}。")
        if item["calls"]:
            lines.append("  关联调用 " + _when(trace, item["calls"][:3]) + "。")
    if len(findings) > 3:
        lines += ["", f"其余 {len(findings) - 3} 项见完整复核。"]
    return lines + [""]


def _coverage(view):
    pages = {}
    for item in view["items"]:
        for page in item["pages"]:
            pages[page["call"]] = page
    if not pages:
        return []
    lines = ["## 用来排除服务的日志展示了多少", ""]
    for call, page in sorted(pages.items())[:3]:
        shown, total = page["shown"], page["available"]
        lines.append(
            f"- 调用 #{call} 的结果从第 {page['visible_from']} 轮可见。"
            f"本页展示 {shown} 行，省略 {total - shown} 行。"
        )
    lines.extend(["", "各页可能重叠，不能相加。[核对筛选条件及各页计数](coverage.md)", ""])
    return lines


def markdown(raw, trace, draft, notes, *, ticket, matrix=None, conflict=False, tool_note=""):
    """Build inside the publisher, with the same transient sample as the draft."""
    if type(ticket) is not str or not re.fullmatch(r"[0-9a-f]{32}", ticket):
        raise ValueError("invalid review ticket")
    details = f"[查看完整复核]({ticket}/review.md)"
    lines = ["# 本次排障复核", ""]
    if trace["state"] == "record_only":
        return "\n".join([*lines, "本次只记录告警，没有运行诊断。", "", details, ""])
    count = 0
    if draft:
        # Re-derive the candidate while private measurements are still available.
        # Never serialize before/after fields or let the overview authorize edits.
        preview = wording.preview(raw, draft, matrix=matrix, route_conflict=conflict)
        count = len(preview["fields"])
    lines.extend(
        [
            (
                f"共 {trace['turns']} 轮，调用工具 {len(trace['events'])} 次。"
                f"局部修订建议 {count} 处，轨迹规则提示 {len(trace['findings'])} 项。"
            ),
            "",
            details,
            "",
        ]
    )
    if conflict:
        lines += ["本次监控样本核对未通过，已暂停依赖这份监控统计的修订。", ""]
    if trace["state"] == "abstain":
        lines += ["请先核查记录完整性和最终答复，暂缓生成局部修订。", ""]
    elif not count:
        lines += ["没有可单独修订的文字。仍需独立验证诊断结论。", ""]
    if tool_note:
        lines += [tool_note.rstrip(), ""]
    if draft:
        lines += [wording.markdown(draft).rstrip(), ""]
        calls = {i for edit in draft["edits"] for i in edit.get("calls", [])}
        if calls:
            lines += ["### 哪一轮能看到这些依据", "", _when(trace, calls) + "。", ""]
        if any(e.get("basis") == "sample.matrix" for e in draft["edits"]):
            lines += ["上面的交叉计数已在生成本页时用同轮样本复验。日后重建草稿仍需原始样本。", ""]
    if notes["coverage"]:
        lines += _coverage(notes["coverage"])
    if notes["series"]:
        lines += [reported_series.markdown(notes["series"]).rstrip(), ""]
    if payment := incident_payment.inspect(raw, trace):
        lines += [incident_payment.markdown(payment).rstrip(), ""]
    lines += _checks(trace)
    lines += ["原报告未改动。本页只供本地核对，不会发送请求或执行修复。", ""]
    return "\n".join(lines)
