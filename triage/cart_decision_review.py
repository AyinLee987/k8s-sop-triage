"""Private, decision-local comparisons of one cart log draft and one Service draft."""

from __future__ import annotations

from triage import (
    cart_decision,
    cart_gap_coach,
    cart_request_review,
    cart_retrospective,
    cart_service_check,
    holmes_io,
    query_arguments,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)

_LIMITS = {"log_budget": 1, "service_budget": 1}
_INVALID = cart_request_review._INVALID


def _confirmed(call, req, reply):
    params = query_review._object(req["function"]["arguments"])
    result = call["result"]
    body = result.get("data")
    return (
        query_arguments.receipt_consistent(call, req, reply)
        and result.get("status") == "success"
        and "params" in result
        and isinstance(body, str)
        and not tool_evidence.problem(call, params, reply, body.strip(), compare_archive=True)
    )


def _positions(raw, messages):
    archive = {c["tool_call_id"]: (n, c) for n, c in enumerate(raw["tool_calls"], 1)}
    numbers = {}
    bad_logs = set()
    bad_services = set()
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        call, saved = archive[req["id"]]
        numbers[pos["issued"]] = call
        if cart_request_review._page(req, reply):
            if not _confirmed(saved, req, reply):
                bad_logs.add(pos["visible_from"])
        elif cart_service_check._items(req, reply) and not _confirmed(saved, req, reply):
            bad_services.add(pos["visible_from"])
    return (
        numbers,
        {key: entry[0] for key, entry in archive.items()},
        min(bad_logs, default=None),
        min(bad_services, default=None),
    )


def _immediate(messages, index):
    """Do not cherry-pick an action in a parallel batch or skip over a delayed reply."""
    if index >= len(messages) or messages[index]["role"] != "assistant":
        return "other", []
    calls = messages[index].get("tool_calls") or []
    if not calls:
        return "stop", []
    if len(calls) != 1 or index + 2 >= len(messages) or messages[index + 2]["role"] != "assistant":
        return "other", []
    reply = messages[index + 1]
    if reply["role"] != "tool" or reply["tool_call_id"] != calls[0]["id"]:
        return "other", []
    return "compare", messages[index : index + 2]


def _groups(note):
    return [
        {k: row[k] for k in ("service", "pairs", "state", "selector", "ports", "selected_app") if k in row}
        for row in note["groups"]
    ]


def _compare(messages, index, row, by_id, bad_logs, bad_services):
    prefix = messages[:index]
    decision = row["decision"]
    action, extra = _immediate(messages, index)
    if not extra:
        return {"comparison": action}
    if bad_logs is not None and bad_logs <= decision + 1:
        return {"comparison": "unverified"}
    result = cart_decision.link(prefix, extra, budget=1)
    if not result:
        return {"comparison": "other"}
    note = {
        "comparison": "matched",
        "reply": by_id[extra[1]["tool_call_id"]],
        "logs": {k: len(v) for k, v in result.items()},
    }
    if not result["recovered"]:
        return note
    if bad_services is not None and bad_services <= decision + 1:
        return {**note, "service_comparison": "unverified"}
    plan = cart_service_check.preview(prefix, extra, **_LIMITS)
    note["groups"] = _groups(plan.summary)
    if not plan.queries:
        return note
    action, next_step = _immediate(messages, index + 2)
    if not next_step:
        return {**note, "service_comparison": action}
    if bad_services is not None and bad_services <= decision + 2:
        return {**note, "service_comparison": "unverified"}
    linked = cart_service_check.link(prefix, extra, next_step, **_LIMITS)
    if not linked:
        return {**note, "service_comparison": "other"}
    return {
        **note,
        "groups": _groups(linked),
        "service_comparison": "matched",
        "service_reply": by_id[next_step[1]["tool_call_id"]],
    }


def inspect(raw, trace):
    """Plan before reading later actions. Check the archive separately, never fill in a missing reply."""
    try:
        messages = holmes_io.evidence_history(raw)
        if not messages or messages[-1].get("tool_calls") or not turn_replay.project(raw, trace)["available"]:
            return None
        numbers, by_id, bad_logs, bad_services = _positions(raw, messages)
        rows, notes = [], []
        for i, msg in enumerate(messages):
            if msg["role"] != "assistant" or not (plan := cart_decision.preview(messages[:i], budget=1)):
                continue
            info = plan.summary
            if bad_logs is not None and bad_logs <= info["decision"]:
                continue
            gap = cart_gap_coach.advise(messages[:i])
            notes.append(gap)
            sources = gap["sources"]
            row = {
                "sources": [{"call": numbers[s["issued"]], "reason": s["reason"]} for s in sources],
                **{k: info[k] for k in ("decision", "targets", "covered", "pending")},
            }
            if plan.queries:
                (draft,) = plan.queries
                row.update(call=numbers[draft.issued], lines=list(draft.completion_lines))
                row.update(_compare(messages, i, row, by_id, bad_logs, bad_services))
            else:
                row["comparison"] = "no_plan"
            rows.append(row)
        if not rows:
            return None
        result = {"version": 1, "decisions": rows}
        if bad_logs is None:
            result["retrospective"] = cart_retrospective.summarize(messages, numbers, notes)
        return result
    except _INVALID:
        return None


_COMPARISONS = {
    "stop": "下一步没有工具调用。",
    "other": "下一步与单次计划无法直接比较。其他查法可能同样有效。",
    "unverified": "回包与归档无法核对，暂不判断效果。",
    "no_plan": "现有上限或已发出的查询不支持新增计划。",
}
_STATE = {
    "selected": "建议核对选择器和目标端口",
    "pending": "超出本轮预算，待核对",
    "already_issued": "已有同参数查询，先检查回包",
    "conflict": "配置有冲突，先核对版本和生效时间",
    "unverified": "未取得可验证的完整配置",
    "observed": "此前已核对",
    "checked": "已按建议核对",
}
_DIFFERENCE = {"matches": "相符", "different": "不同"}


def _services(row):
    items = []
    if "service_reply" in row:
        items.append(f"  - 下一次服务查询见调用 #{row['service_reply']}。")
    for group in row.get("groups", ()):
        line = f"  - {group['service']} 涉及 {group['pairs']} 笔，" + _STATE[group["state"]]
        if "selector" in group:
            line += (
                f"。选中 {group['selected_app']}，选择器与清单{_DIFFERENCE[group['selector']]}，"
                f"端口字段与清单{_DIFFERENCE[group['ports']]}"
            )
        items.append(line + "。")
    if row.get("service_comparison") in _COMPARISONS:
        items.append("  - 服务核对进度。" + _COMPARISONS[row["service_comparison"]])
    return items


def markdown(note):
    lines = [
        "## 购物车错误的补查与回包",
        "",
        "每轮最多建议补查一页日志，再核对一个 Service。调用编号按本次归档排列。",
        "",
    ]
    for row in note["decisions"]:
        sources = "、".join(f"#{s['call']}" for s in row["sources"])
        lines.append(
            f"- 第 {row['decision']} 轮，调用 {sources} 共 {row['targets']} 笔缺少配对错误的 GET /cart 500。"
        )
        if "call" in row:
            positions = "、".join(map(str, row["lines"]))
            lines.append(
                f"  - 首选调用 #{row['call']} 的第 {positions} 行，按同一请求查找开始、错误和完成事件。"
                f"计划覆盖 {row['covered']} 笔，另有 {row['pending']} 笔待查。"
            )
        if row["comparison"] != "matched":
            lines.append("  - " + _COMPARISONS[row["comparison"]])
            continue
        logs = row["logs"]
        lines.append(
            f"  - 调用 #{row['reply']} 符合计划。配对 {logs['recovered']} 笔，"
            f"未配对 {logs['unresolved']} 笔，冲突 {logs['conflict']} 笔，待查 {logs['pending']} 笔。"
        )
        lines.extend(_services(row))
    lines.extend(
        [
            "",
            "各轮按当时可见证据独立核对，可能重复。计划覆盖不等于找回证据。未发送查询，实际接收进程与方法执行情况仍未知。",
            "",
        ]
    )
    lines.extend(cart_retrospective.markdown(note.get("retrospective")))
    return "\n".join(lines)


def preferred(note):
    """Skip duplicate ping advice only for a page actually chosen on the same decision."""
    return {(row["call"], row["decision"]) for row in note["decisions"] if "call" in row} if note else set()
