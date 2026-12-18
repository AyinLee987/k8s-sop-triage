"""Verify a returned log size refusal. No prediction from line count or inference about unseen logs."""

from __future__ import annotations

import re

from triage import holmes_io, query_arguments, tool_evidence, trajectory

TITLE = "日志结果超过工具的返回上限"
ADVICE = (
    "先记录原查询的时间范围，再分段查询或按已知请求标识筛选。"
    "保留各段覆盖范围，避免重试时相对窗口漂移。"
)
DETAIL = "本次没有返回日志正文。不能据此认定没有匹配记录，也无法推算通用的安全行数。"
_TOOL = "fetch_pod_logs"
_REFUSAL = re.compile(
    r"The tool call result is too large to return: ([1-9][0-9]{0,8})/([1-9][0-9]{0,8}) tokens\.\n\n"
    r"Try to repeat the query but proactively narrow down the result so that the tool answer "
    r"fits within the allowed number of tokens\."
)
_INVALID = (
    TypeError,
    ValueError,
    KeyError,
    AttributeError,
    OverflowError,
    RecursionError,
)


def confirmed(call, request, reply):
    """Return only the reported threshold. The numerator may be a sentinel."""
    try:
        saved = call["result"]
        if (
            saved["status"] != "error"
            or saved.get("data") not in (None, "")
            or request["function"]["name"] != _TOOL
            or reply["role"] != "tool"
            or not isinstance(request["id"], str)
            or not request["id"].strip()
            or not query_arguments.receipt_consistent(call, request, reply)
        ):
            return None
        error = saved["error"]
        diagnostic = error.replace("\r\n", "\n")
        match = _REFUSAL.fullmatch(diagnostic)
        if not match or int(match[1]) <= int(match[2]):
            return None
        if not all(
            tool_evidence.agrees_with_error(part, error)
            for part in (saved, call, reply)
        ):
            return None
        params = holmes_io.parse_object(request["function"]["arguments"])
        if not tool_evidence.parameters_match(_TOOL, params, saved["params"]):
            return None
        problem, body = tool_evidence.unpack(
            reply["content"], params, request["id"], _TOOL, require_echo=True
        )
        if not problem and body == diagnostic + ":\n\n":
            return int(match[2])
    except _INVALID:
        pass
    return None


def inspect(raw, trace):
    """Use archive coordinates for the timeline, even if parallel replies arrived out of order."""
    shown = trace.get("events") or []
    if not any(e.get("tool") == _TOOL and e.get("status") == "error" for e in shown):
        return None
    events = trajectory.observation_events(raw)
    if not events or len(events) != len(shown):
        return None
    try:
        requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
        rows = []
        for event, displayed, call in zip(
            events, shown, raw["tool_calls"], strict=True
        ):
            if event["tool"] != _TOOL or event["status"] != "error":
                continue
            cid = call["tool_call_id"]
            if not (cap := confirmed(call, requests[cid], replies[cid])):
                continue
            # The review may add a later successful retry. It is never evidence
            # of this refusal and must not affect this note in either direction.
            original = {k: v for k, v in displayed.items() if k != "follow_up"}
            if (
                original != event
                or not event["turn"] < event["visible_from"] <= trace["turns"]
            ):
                return None
            rows.append(
                {
                    "call": event["call"],
                    "turn": event["turn"],
                    "visible_from": event["visible_from"],
                    "cap": cap,
                }
            )
    except _INVALID:
        return None
    if rows:
        return {
            "version": 1,
            "rows": sorted(rows, key=lambda row: (row["visible_from"], row["call"])),
        }
    return None


def observation(row):
    return f"第 {row['turn']} 轮发出的查询在第 {row['visible_from']} 轮可见，工具报告超过 {row['cap']:,} token 的上限。"


def markdown(view):
    if not view:
        return ""
    lines = [f"## {TITLE}", ""]
    lines.extend(f"- 回包 #{row['call']}　{observation(row)}" for row in view["rows"])
    return "\n".join([*lines, "", DETAIL + ADVICE, ""])
