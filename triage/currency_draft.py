"""Reversible local review of two time citations, never a verdict on the failure mechanism."""

from __future__ import annotations

from copy import deepcopy

from triage import currency_timing as timing
from triage import (
    grading_feedback,
    holmes_io,
    log_claim_evidence,
    log_funnel,
    log_pages,
    tool_evidence,
    tool_followup,
    trajectory,
)
from triage.reviewer import digest

_SERVICES = {timing._FE, timing._CO, timing._FX}
_INVALID = (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError, OverflowError)


def _bound(raw, trace):
    """Check all successful pages for these three services, including those outside the final citations."""
    params, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, params, conflicts=conflicts)
    if not events:
        return None
    needed = {
        e["call"]
        for e in events
        if e["tool"] == "fetch_pod_logs" and e["status"] == "success" and e.get("service") in _SERVICES
    }
    if not needed or needed.intersection(conflicts):
        return None
    history = holmes_io.evidence_history(raw)
    requests = {q["id"]: q for m in history for q in m.get("tool_calls") or []}
    replies = {m["tool_call_id"]: m for m in history if m.get("role") == "tool"}
    checked = []
    pids = set()
    for e, body, footer, counts in log_pages.validated_pages(raw, events, params, _SERVICES):
        n = e["call"]
        call = raw["tool_calls"][n - 1]
        cid = call["tool_call_id"]
        args = params[n]
        if (
            n not in needed
            or not holmes_io._same_json(call["result"].get("params"), args)
            or not log_claim_evidence._consistent(call, requests[cid], replies[cid])
            or not tool_followup._verified(raw, replies, n, args)
            or tool_evidence.unpack(replies[cid]["content"], args, cid, "fetch_pod_logs", require_echo=True)[0]
        ):
            return None
        totals = log_funnel.visible_totals(args, call["result"]["data"])
        if (
            not totals
            or totals["multiple_containers"]
            or counts[:3] != tuple(totals[k] for k in ("total", "shown", "available"))
        ):
            return None
        if e["service"] == timing._FX and timing._currency_page(body):
            rows = timing._read(body, args, footer, timing._FX)
            # New fields, including a trace or attempt ID on a different
            # currency page, can change which associations are justified.
            if not rows or any(
                set(row.data) != {"hostname", "message", "name", "pid", "severity", "time"} for row in rows
            ):
                return None
            pids.update(row.data["pid"] for row in rows)
        needed.remove(n)
        checked.append(n)
    return sorted(checked) if not needed and len(pids) == 1 else None


def _draft(note):
    fe, co, fx = [note[s]["call"] for s in ("frontend", "checkout", "currency")]
    end = note["order_lines"][-1]
    start = note["home_lines"][0]
    listed = note["home_list_line"]
    converted = note["home_gap_lines"][-1]
    first, last = note["order_gap_lines"]
    home = (
        f"按日志打印时间，前端 #{fe} 第 {start} 行首页开始约 {note['home_list_ms']:.3f} 毫秒后，"
        f"货币服务 #{fx} 第 {listed} 行有支持币种查询。第 {converted} 行记录换汇成功，"
        f"距同一首页开始约 {note['home_last_conversion_ms']:.3f} 毫秒。跨服务时钟未校准，缺少共同 RPC 编号，"
        f"无法确认这笔首页的支持币种查询等待了 {note['claimed_list_ms']} 毫秒。"
    )
    overlap = (
        f"按同一前端时钟，#{fe} 第 {end} 行下单请求结束约 {note['order_to_home_ms']:.3f} 毫秒后，"
        f"第 {start} 行这笔首页请求才开始。下单 #{co} 的入口与支付成功相隔约 {note['order_to_payment_ms']:.3f} 毫秒，"
        f"货币服务 #{fx} 第 {first}、{last} 行两次换汇成功日志相隔 {note['order_gap_ms']:g} 毫秒。"
        "所举两笔前端请求没有重叠，未展示的其他首页仍可能并发。仅凭这些记录无法判断是否发生进程停顿。"
    )
    return [(note["home_evidence"], home), (note["overlap_evidence"], overlap)]


def _build(raw):
    if grading_feedback.FIELDS.intersection(raw) or raw.get("record_only"):
        return None
    trace = trajectory.review(raw)
    note = timing.inspect(raw, trace)
    if not note:
        return None
    report = trajectory.parse_report(raw)
    index = int(note["claim"].split(".")[1])
    mentions = [
        (key, i)
        for key in ("root_causes", "not_causes")
        for i, c in enumerate(report.get(key, []))
        if timing._FX in trajectory.object_services(c["object"])
    ]
    if mentions != [("root_causes", index)] or not (bound := _bound(raw, trace)):
        return None
    evidence = report["root_causes"][index]["evidence"]
    edits = []
    for j, text in _draft(note):
        edits.append(
            {
                "field": f"root_causes.{index}.evidence.{j}",
                "before_digest": digest(evidence[j]),
                "replacement": text,
            }
        )
    return {
        "version": 1,
        "record_digest": digest(raw),
        "report_turn": trace["turns"],
        "references": [note[k]["call"] for k in ("frontend", "checkout", "currency")],
        "checked_calls": bound,
        "other_evidence": len(evidence) - 2,
        "edits": edits,
    }


def plan(raw):
    """Generate only the local two-citation proposal. Never export the original prose."""
    try:
        return _build(raw)
    except _INVALID:
        return None


def preview(raw, supplied):
    """Revalidate the entire proposal before creating a private report copy. Do not serialize it."""
    expected = plan(raw)
    if expected is None or not holmes_io._same_json(expected, supplied):
        raise ValueError("unverified currency citations")
    report = deepcopy(trajectory.parse_report(raw))
    for edit in expected["edits"]:
        _, i, _, j = edit["field"].split(".")
        report["root_causes"][int(i)]["evidence"][int(j)] = edit["replacement"]
    return report


def restore(raw, candidate):
    """Discard an exact preview, retaining the verified source report and all original evidence."""
    draft = plan(raw)
    if not draft or not holmes_io._same_json(preview(raw, draft), candidate):
        raise ValueError("unexpected report differences")
    return deepcopy(trajectory.parse_report(raw))
