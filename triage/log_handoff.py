"""Report exactly how many selected rows survived each verified log page. Local only."""

from __future__ import annotations

from collections import Counter

from triage import (
    holmes_io,
    log_claim_evidence,
    log_control,
    log_funnel,
    log_pages,
    log_preview,
    log_stages,
    log_time,
    tool_evidence,
    trajectory,
    turn_replay,
)
from triage.boutique import SERVICES

_TOOL = "fetch_pod_logs"
_INVALID = (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, OverflowError)


def _empty_counts(params, text):
    """Count a verified empty display without authorizing an interval or a retry."""
    if log_stages._scope(params):
        return log_stages._formatted_empty(params, text)
    if not log_stages._request_service(params) or not isinstance(text, str) or len(text) > 65536:
        return None
    if not log_pages._paired_relative(params):
        start = log_time.timestamp_ns(params["start_time"])
        if not start or start < 0 or start % log_time.NS or params["end_time"] is not None:
            return None
    _, footer = log_preview.split_output(text.replace("\r\n", "\n"))
    if not footer or not log_pages._time_bounds(params, footer, require_closed=False):
        return None
    return log_stages._formatted_empty(params, text)


def _counts(raw, event, sent, requests, replies):
    call = raw["tool_calls"][event["call"] - 1]
    result = call["result"]
    cid = call["tool_call_id"]
    reply = replies[cid]
    service = event.get("service")
    saved = result.get("params")
    data = result.get("data")
    if (
        service not in SERVICES
        or not event.get("boutique")
        or not event.get("target")
        or not isinstance(sent, dict)
        or not log_control._identified(sent.get("namespace"), sent.get("pod_name"), service)
        or not isinstance(saved, dict)
        or saved.keys() != log_stages._FIELDS
        or not tool_evidence.parameters_match(_TOOL, sent, saved)
        or not log_claim_evidence._consistent(call, requests[cid], reply)
        or reply.get("name") != _TOOL
        or type(result.get("return_code")) is not int
        or result["return_code"] != 0
        or tool_evidence.result_problem(call, sent, message=reply)
        or not isinstance(data, str)
    ):
        return None
    state, body = turn_replay.visible_body(sent, reply, _TOOL)
    if state != "verified" or body != data.replace("\r\n", "\n"):
        return None
    if event["status"] == "success" and log_preview.clipped(body):
        if info := log_funnel.clipped_display(saved, body):
            return {"state": "unverified", "clipping": info}
        return None
    if event["status"] == "no_data":
        page = _empty_counts(saved, body)
        if not page:
            return None
        shown = available = 0
    else:
        # Only interpret the display counters. The formatter supports mixed
        # or open time bounds for which we cannot infer a reliable interval.
        if not (page := log_funnel._formatted_totals(saved, body, stages=True)):
            return None
        shown, available = page["shown"], page["available"]
    # Count a removed line once, at the first predicate that discarded it.
    # The formatter prints post-time rows as "Remaining" under the exclusion.
    losses = {
        "include": page["total"] - page["matched"],
        "exclude": page["excluded"],
        "time": page["matched"] - page["excluded"] - available,
    }
    return {
        "service": service,
        "target": event["target"],
        "state": "omitted" if shown < available else "displayed" if shown else "empty",
        "total": page["total"],
        "available": available,
        "shown": shown,
        "omitted": available - shown,
        "losses": losses,
        "literal_include": saved["filter"] == "null",
        "literal_exclude": saved["exclude_filter"] == "null",
        "text_filter": bool(saved["filter"] or saved["exclude_filter"]),
        "time_filter": bool(saved["start_time"] or saved["end_time"]),
        "multiple_containers": page["multiple_containers"],
    }


def _inspect(raw, trace):
    params, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, params, conflicts=conflicts, allow_abstain=True)
    if not events:
        return None
    for key, expected in (("num_compactions", 0), ("num_llm_calls", trace["turns"])):
        if key in raw and (not holmes_io.valid_counter(raw[key]) or raw[key] != expected):
            return None
    requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
    rows = []
    for event in events:
        if event["tool"] != _TOOL:
            continue
        row = {k: event[k] for k in ("call", "turn", "visible_from")}
        n = event["call"]
        values = None
        # Generic empty-page checks use retry-compatible windows. Recheck
        # only that specific abstention, never a receipt or identity conflict.
        display_only = (
            conflicts.get(n) == "empty_page"
            and event["status"] == "no_data"
            and not log_stages._scope(params.get(n))
        )
        if (
            (n not in conflicts or display_only)
            and event["visible_from"] <= trace["turns"]
            and event["status"] in ("success", "no_data")
        ):
            try:
                values = _counts(raw, event, params.get(n), requests, replies)
                if values and display_only:
                    values["display_only"] = True
            except _INVALID:
                pass
        if values is None:
            values = {"state": "error" if event["status"] == "error" else "unverified"}
        rows.append({**row, **values})
    if not rows:
        return None
    return {"version": 2, "rows": sorted(rows, key=lambda r: (r["visible_from"], r["turn"], r["call"]))}


def inspect(raw, trace=None):
    """No clause, score or subsequent page determines the coverage of an earlier page."""
    try:
        return _inspect(raw, trajectory.review(raw) if trace is None else trace)
    except _INVALID:
        return None


def summary(report):
    rows = report["rows"]
    kinds = Counter(r["state"] for r in rows)
    return {
        "calls": len(rows),
        **{key: kinds[key] for key in ("omitted", "displayed", "empty", "error", "unverified")},
        "mixed": sum(bool(r.get("multiple_containers")) for r in rows),
        "mixed_omitted": sum(r["state"] == "omitted" and r["multiple_containers"] for r in rows),
        "selection_only": sum(r["state"] == "displayed" and r["available"] < r["total"] for r in rows),
    }


def markdown(report):
    if not report:
        return ""
    total = summary(report)
    lines = [
        "## 日志交接",
        "",
        f"共 {total['calls']} 次。显示上限省略了行的有 {total['omitted']} 次，筛选后全部展示的有 {total['displayed']} 次，另有 {total['empty']} 次空页、{total['error']} 次工具错误、{total['unverified']} 次未核实。",
        "",
        "按包含、排除、时间的处理顺序，每行日志只计入首次移除它的一步。可展示行数是应用条件后、显示上限前的行数。多容器只列合计。各次查询可能重叠，不能累加。完整展示不代表覆盖整个服务或故障时段。",
        "",
        "| 调用 | 可见轮 | 服务与目标 | 筛选前 | 未命中包含条件 | 被排除 | 窗外 | 已展示 / 可展示 | 省略 | 条件 |",
        "|---:|---:|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in report["rows"]:
        first = f"| #{r['call']} | {r['visible_from']} |"
        if r["state"] in ("error", "unverified"):
            label = "工具错误" if r["state"] == "error" else "未核实"
            if clipped := r.get("clipping"):
                label = (
                    f"未核实，含截断标记。页脚声明展示 {clipped['selected']} 行，"
                    f"标记后可见 {clipped['delivered']} 行。另有 {clipped['omitted']} 行因展示上限省略。"
                )
            lines.append(f"{first} — | — | — | — | — | — | — | {label} |")
            continue
        tags = [
            label
            for key, label in (
                ("time_filter", "时间"),
                ("text_filter", "文本"),
                ("multiple_containers", "多容器"),
            )
            if r[key]
        ]
        if r.get("literal_include"):
            tags.append("包含 null")
        if r.get("literal_exclude"):
            tags.append("排除 null")
        if r.get("display_only"):
            tags.append("仅核对计数")
        loss = r.get("losses")
        removed = " | ".join(f"{loss[k]:,}" for k in ("include", "exclude", "time")) if loss else "— | — | —"
        display = f"{r['shown']:,} / {r['available']:,}" if r["available"] else "空页"
        omitted = f"**{r['omitted']:,}**" if r["omitted"] else "0"
        lines.append(
            f"{first} {r['service']} · {r['target']} | {r['total']:,} | {removed} | {display} | {omitted} | {'、'.join(tags) or '—'} |"
        )
    if any(r.get("literal_include") or r.get("literal_exclude") for r in report["rows"]):
        lines.extend(["", "文本 null 匹配不区分大小写，也能匹配 NullPointerException。请核对筛选意图。"])
    return "\n".join(
        [*lines, "", "如需补查，先确认是否保留了当时的输入。重新读取时，日志和时间窗都可能已变化。", ""]
    )


def batch(entries):
    """Index investigations, not pooled logs. Each local review retains the per-call detail."""
    lines = [
        "| 记录 | 查询 | 省略行的页 | 仅筛选减少 | 多容器页 | 空页 | 工具错误 | 未核实 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    totals = Counter()
    keys = ("calls", "omitted", "selection_only", "mixed", "empty", "error", "unverified")

    def show(title, data):
        return "| " + title + " | " + " | ".join(str(data[k]) for k in keys) + " |"

    for name, (ticket, note) in sorted(entries.items()):
        counts = summary(note)
        totals.update(counts)
        lines.append(show(f"[{name}]({ticket}/review.md)", counts))
    lines.extend(
        [show("总计", totals), "", "多容器页可与其他列重叠。仅筛选减少指行数减少，但筛选后全部展示。", ""]
    )
    for name, (ticket, note) in sorted(entries.items()):
        lines.extend(
            [f"## [{name}]({ticket}/review.md)", "", markdown(note).replace("## 日志交接", "### 日志交接", 1)]
        )
    return "\n".join(lines)
