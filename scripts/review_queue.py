"""Route original local investigations to review. Never ingest grades or publish repaired answers."""

from __future__ import annotations

from collections import Counter
from itertools import groupby

from scripts import review_outcomes, tool_coach_replay
from triage import (
    coach_feedback,
    container_evidence,
    diagnosis_draft,
    grading_feedback,
    holmes_io,
    log_filter_guard,
    query_arguments,
    query_review,
    table_columns,
    table_dispatch,
    tool_coach,
    tool_retry_context,
    trajectory,
)

_GROUPS = {
    "syntax": "核对格式草稿",
    "tools": "核对工具提示",
    "unverified": "先核对工具回执",
    "malformed": "结构损坏，无可核实的格式草稿",
    "nonfinal": "结论后仍有正文",
    "invalid": "运行或轨迹不完整",
    "feedback": "已启用提示实验，按原实验复核",
    "none": "两项检查均未触发",
}
_INVALID = (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError)


def _entry(group, *, syntax=None, hints=(), report="invalid", tools="unavailable"):
    return {
        "group": group,
        "priority": group in ("syntax", "tools"),
        "report": report,
        "tools": tools,
        "syntax": syntax,
        "hints": list(hints),
    }


def _local_service_hint(request, reply, row):
    """Verify a local-only jq warning. Never infer delivery of a legacy feedback annotation."""
    item = tool_coach.local_service_offer(request, reply)
    return (
        item is not None
        and all(item.summary[k] == row[k] for k in ("code", "action"))
        and tool_coach.describe(item) == row["advice"]
    )


def _hints(raw, replay):
    """Verify the visible warning separately from a client's ability to support its delivery."""
    args = replay["query_arguments"]
    selected = replay["rows"] + args["rows"]
    if any(len({r[field] for r in selected}) != len(selected) for field in ("issued", "call")):
        raise ValueError("ambiguous warning")
    messages = holmes_io.history(raw)
    requests = {
        req["id"]: req for msg in messages if msg["role"] == "assistant" for req in msg.get("tool_calls") or ()
    }
    replies = {msg["tool_call_id"]: msg for msg in messages if msg["role"] == "tool"}
    mode = coach_feedback.ARGUMENT_MODE
    hints = []
    for r in sorted(selected, key=lambda item: (item["visible_from"], item["issued"])):
        call = raw["tool_calls"][r["call"] - 1]
        cid = call["tool_call_id"]
        request, reply = requests[cid], replies[cid]
        local = _local_service_hint(request, reply, r)
        confirmed = (
            r["also_localized"] is True
            and (local or bool(coach_feedback.hint(request, reply, mode=mode)))
            and coach_feedback.supports_hint(request, reply, call, mode=mode)
        )
        hints.append(
            {
                **{k: r[k] for k in ("call", "issued", "turn", "visible_from", "code", "action")},
                "confirmed": confirmed,
                "advice": r["advice"] if confirmed else None,
            }
        )
        if confirmed and local:
            hints[-1]["local_only"] = True
        if confirmed and r["code"] == "columns":
            params = query_review._object(request["function"]["arguments"])
            # A service-label control still needs scope review after its draft is withheld.
            projection = table_columns._columns(params) if params else None
            if table_columns.needs_filter_check(params) and (
                r["action"] == "preview" or (projection and projection[0] == "service_label")
            ):
                hints[-1].update(
                    action="verify", text_filter=True, advice=r["advice"] + table_columns.FILTER_NOTE
                )
        if (
            confirmed
            and r["code"] == "log_unquoted"
            and (warning := log_filter_guard.inspect(request["function"]["arguments"]))
        ):
            hints[-1].update(action="verify", advice=log_filter_guard.describe(warning), filter_warning=warning)
    # A competing request body can suppress an online hint altogether.
    # It still requires review even when there is no hint to compare.
    disputed = any(
        not query_arguments.one_text_channel(call, requests[cid], replies[cid])
        for call in raw.get("tool_calls", [])
        for cid in (call["tool_call_id"],)
        if call.get("tool_name") in query_review.TOOLS and isinstance(call.get("result"), dict)
    )
    if disputed or replay["reference_only"] or args["reference_only"] or not all(h["confirmed"] for h in hints):
        status = "unverified"
    elif replay["reference"] == "tool_only":
        status = "tool_only"
    elif replay["reference"] != "ready" or args["reference"] != "ready":
        status = "unverified"
    else:
        status = "verified"
    return status, hints


def _freeze(raw):
    text = raw.get("result", raw.get("analysis"))
    if raw.get("record_only") or holmes_io.terminal_problem(raw, text, chat="result" not in raw):
        return _entry("invalid")
    if grading_feedback.verified_assignment(raw):
        return _entry("feedback", report="experiment", tools="experiment")
    trace = trajectory.review(raw)
    issues = {row["code"] for row in trace["findings"] if row["action"] == "abstain"}
    if issues - {"malformed_report", "nonfinal_report"}:
        return _entry("invalid")
    if not holmes_io.replay_counts_match(raw, trace["turns"]):
        return _entry("invalid")
    if "result" not in raw and not holmes_io.supported_tool_prompt(raw):
        return _entry("invalid")
    report = "ready"
    if issues:
        report = "nonfinal" if "nonfinal_report" in issues else "malformed"
    replay = tool_coach_replay.review(raw, query_arguments=True)
    tools, hints = _hints(raw, replay)
    draft = diagnosis_draft.diagnostic(raw, trace)
    syntax = None
    if draft:
        syntax = {
            "kind": draft["kind"],
            "ambiguous": bool(draft["alternative_splits"]),
            "trailing_markers": bool(draft["trailing_markers"]),
        }
        group = "syntax"
    elif issues:
        group = report
    elif tools != "verified":
        group = "unverified"
    else:
        group = "tools" if hints else "none"
    result = _entry(group, report=report, tools=tools, syntax=syntax, hints=hints)
    indices = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
    messages = holmes_io.history(raw)
    if columns := table_dispatch.checks(messages, indices):
        result["column_checks"] = columns
    warnings = log_filter_guard.planned(messages, indices)
    # A quote draft is already handled on its verified hint. Here only show conflicts in valid JSON.
    if sent := [w for w in warnings if w["source"] == "sent"]:
        result["filter_checks"] = sent
    return result


def freeze(raw):
    """No filename, reference answer, keyword rule or final verdict enters the screen."""
    try:
        return _freeze(raw)
    except _INVALID:
        return _entry("invalid")


def local_entry(raw):
    """Attach optional decision-time context only to confirmed hints in the local queue."""
    row = freeze(raw)
    needed = {h["visible_from"] for h in row["hints"] if h["confirmed"]}
    if not needed:
        return row
    contexts = {}
    turn = 0
    messages = holmes_io.history(raw)
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant":
            continue
        turn += 1
        if turn in needed:
            try:
                contexts.update(tool_retry_context.at_decision(messages[:i]))
            except _INVALID:
                continue
    for hint in row["hints"]:
        if not hint["confirmed"]:
            continue
        key = tuple(hint[k] for k in ("issued", "turn", "visible_from", "code"))
        context = contexts.get(key, {"route": "unknown"})
        if hint.get("filter_warning") and context["route"] == "review_preview":
            context = {**context, "route": "check_log_filter"}
        hint["next"] = context
    if snapshots := review_outcomes.attach(raw, row["hints"]):
        row["container_links"] = snapshots
    return row


def build(entries):
    """The local review writer supplies its own ticket IDs and constrained source names."""
    order = {k: i for i, k in enumerate(_GROUPS)}
    rows = sorted(entries, key=lambda row: (order[row["group"]], row["source"]))
    return {
        "version": 1,
        "runs": len(rows),
        "priority": sum(r["priority"] for r in rows),
        "groups": dict(Counter(r["group"] for r in rows)),
        "rows": rows,
    }


def _display_advice(hint):
    if not hint["confirmed"]:
        return "提示尚未核实，先核对回执。"
    label = "仅本地复查。旧版未下发此提示。" if hint.get("local_only") else ""
    return label + hint["advice"]


def markdown(queue):
    lines = [
        "# 排障复核清单",
        "",
        f"共 {queue['runs']} 份。优先核对 {queue['priority']} 份，先看可逆格式草稿，再核对工具提示。",
        "清单只供本地定位。没有改写报告、重发请求或重新评分。未触发不代表报告正确。",
    ]
    contexts = (h["next"] for r in queue["rows"] for h in r["hints"] if "next" in h)
    if actions := tool_retry_context.overview(contexts):
        lines.append(f"按提示首次可见时统计，{actions}。同一份记录可能有多项。")
    if overview := review_outcomes.overview(queue["rows"]):
        lines.append(overview)
    previous = None
    for row in queue["rows"]:
        group = row["group"]
        if group != previous:
            lines.extend(["", f"## {_GROUPS[group]}（{queue['groups'][group]}）"])
            previous = group
        stem = row["ticket"]
        lines.extend(["", f"### [{row['source']}]({stem}/review.md)", ""])
        if note := row["syntax"]:
            lines.append(f"- [查看标点位置]({stem}/syntax.json)。修订后仍须人工确认原意。")
            if note["ambiguous"]:
                lines.append("- 引号还可能是分项边界，需对照原文。")
            if note["trailing_markers"]:
                lines.append("- 结论后另有协议标记，请核对结束位置。")
        if row["tools"] == "unverified":
            lines.append("- 工具提示和回执未能完全核对，请检查对应的请求与原始返回。")
        if row["tools"] == "tool_only":
            lines.append("- 仅能核对部分工具记录，原报告仍然弃权。")
        for check in row.get("column_checks", []):
            lines.append(
                f"- 第 {check['turn']} 轮发出前，归档 #{check['call']}。"
                f"此前第 {check['visible_from']} 轮已看到 #{check['prior_call']} 的报错。"
                + table_dispatch.describe(check)
            )
        for warning in row.get("filter_checks", []):
            lines.append(
                f"- 第 {warning['turn']} 轮发出前，归档 #{warning['call']}，本批第 {warning['position']} 项。"
                + log_filter_guard.describe(warning)
            )
        for hint in row["hints"]:
            message = _display_advice(hint)
            lines.append(
                f"- 第 {hint['visible_from']} 轮可见，归档 #{hint['call']}，发出顺序 {hint['issued']}。{message}"
            )
            if context := hint.get("next"):
                lines.append("  - 当时下一步　" + tool_retry_context.describe(context))
        lines.extend(review_outcomes.notes(row["hints"], row.get("container_links", ())))
    return "\n".join(lines) + "\n"


_HINT_LABELS = {
    "columns": "表格列",
    "selector": "选择器",
    "jq_index": "jq 取值",
    "jq_iterate": "jq 遍历",
    "jq_syntax": "jq 语法",
    "log_unquoted": "日志参数引号",
    "log_missing_value": "日志参数缺值",
    "query_unquoted": "查询参数引号",
}


def _visible_group(hints):
    lines = []
    for hint in hints:
        lines.append(
            f"- **{_HINT_LABELS.get(hint['code'], '工具参数')}** · 归档 #{hint['call']}，"
            f"第 {hint['turn']} 轮发出，发出序号 {hint['issued']}。{_display_advice(hint)}"
        )
        lines.append("  - " + tool_retry_context.describe(hint["next"]))
    return lines


def first_visible(row):
    """Keep the earliest batch independent of retrospective evidence and later failures."""
    if row["tools"] not in ("verified", "tool_only") or not row["hints"]:
        return ""
    if not all(h["confirmed"] for h in row["hints"]):
        return ""
    ordered = sorted(row["hints"], key=lambda h: (h["visible_from"], h["issued"]))
    batches = groupby(ordered, key=lambda h: h["visible_from"])
    turn, earliest = next(batches)
    group = list(earliest)
    lines = [
        "## 最早能核对的工具问题",
        "",
        f"第 {turn} 轮可见，共 {len(group)} 项。按看到返回的时间定位，不据此判定失败原因。",
        "",
    ]
    if row["tools"] == "tool_only":
        lines.extend(["本轮只能核查工具记录，最终答复仍需人工确认。", ""])
    lines.extend(_visible_group(group))
    # A later query may cover more than one batch. Join once, keeping every original reference.
    sources = {h["call"] for h in ordered}
    snapshots = container_evidence.restrict(row.get("container_links", []), sources)
    later = review_outcomes.notes(ordered, snapshots)
    remaining = len(ordered) - len(group)
    if later or remaining:
        lines.extend(
            [
                "",
                "### 此后发生了什么",
                "",
                "以下回看后续调用，未用于选择最早轮次。参数一致也不能证明采纳了建议。",
                "",
            ]
        )
    if remaining:
        lines.extend([f"后面另有 {remaining} 项。每一组的建议只用当时已有的信息。", ""])
        for visible, hints in batches:
            lines.extend([f"#### 第 {visible} 轮新看到的工具问题", "", *_visible_group(hints), ""])
        if later:
            lines.extend(["#### 各轮问题的后续对照", "", "下列调用号对应归档编号。找到后续请求不能证明问题已解决。", ""])
    lines.extend(later)
    return "\n".join(lines) + "\n"
