"""Report measured removals by the literal null exclusion in the just-completed batch.

Only the visible request and reply are available. Never interpret a removed
line's contents, clear a filter or recommend repeating the same query.
"""

from __future__ import annotations

import re

from triage import (
    dispatch_review,
    log_arguments,
    log_funnel,
    log_handoff,
    log_preview,
    log_retry,
    log_retry_bounds,
    log_stages,
    query_review,
    tool_coach,
    tool_evidence,
)


def _content(row, multiple, pod):
    """Holmes filters log.content before adding at most one container label."""
    if not multiple:
        return row
    label, sep, content = row.partition(": ")
    name = label.removeprefix(pod + "/")
    if not sep or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name):
        return None
    return content


def _consistent(body, multiple, pod):
    for row in body.splitlines():
        content = _content(row, multiple, pod)
        if content is None or "null" in content.lower():
            return False
    return True


def _notice(position, request, reply):
    fn = request["function"]
    if fn["name"] != log_retry.TOOL:
        return None
    params = query_review._object(fn["arguments"])
    if not log_stages._request_service(params) or params["exclude_filter"] != "null":
        return None
    issue, text = tool_evidence.unpack(
        reply["content"], params, request["id"], log_retry.TOOL, require_echo=True
    )
    if issue or not text or log_preview.clipped(text):
        return None
    page = log_handoff._empty_counts(params, text)
    if page:
        status, shown, available = "no_data", 0, 0
    else:
        page = log_funnel._formatted_totals(params, text, stages=True)
        if not page:
            return None
        status, shown, available = "success", page["shown"], page["available"]
    if not tool_evidence.status_ok(reply, status) or not page["excluded"]:
        return None
    # Apply only a literal implication. Never compile a supplied expression.
    literals = log_retry_bounds._literals(params["filter"] or "")
    forced = literals and all("null" in word for word in literals)
    if forced and page["matched"] != page["excluded"]:
        return None
    # A retained occurrence would contradict this case-insensitive exclusion.
    body, _ = log_preview.split_output(text.lstrip("\n"))
    if not _consistent(body, page["multiple_containers"], params["pod_name"]):
        return None
    order = "在时间筛选前" if params["start_time"] or params["end_time"] else ""
    advice = (
        f"排除条件按文本 null 匹配，{order}移除了 {page['excluded']:,} 行。它也会匹配结构化字段里的空值。"
    )
    if forced:
        advice += "包含条件命中的每一行都会被排除，换时间窗也无法保留匹配行。"
    if page["multiple_containers"]:
        advice += "计数为多容器合计。"
    advice += "请核对是否需要此条件。无法确认被移除的行是否在目标时段内或含有故障证据。"
    return {
        "issued": position["issued"],
        "total": page["total"],
        "matched": page["matched"],
        "excluded": page["excluded"],
        "available": available,
        "shown": shown,
        "multiple_containers": page["multiple_containers"],
        "advice": advice,
    }


def _rejected(request, reply):
    """An unparseable request with this verified validation error returned no log page."""
    text = reply.get("content")
    return (
        isinstance(text, str)
        and text.startswith(tool_evidence._META)
        and log_arguments._namespace_reply(text, request["id"])
        and tool_evidence.agrees_with_error(reply, log_arguments._MISSING)
    )


def _prior(history, targets):
    """Keep one latest unambiguous lookup per name, never crossing a new user turn."""
    active = set()
    for message in reversed(history):
        if message["role"] == "tool":
            active.add(message["tool_call_id"])
        elif message["role"] != "assistant":
            break
    unknown = 0
    latest = {}
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if req["id"] not in active or req["function"]["name"] != log_retry.TOOL:
            continue
        params = query_review._object(req["function"]["arguments"])
        if not log_stages._request_service(params):
            if not (params is None and _rejected(req, reply)):
                # A new, unidentified query could supersede any earlier result.
                latest.clear()
                unknown = pos["turn"]
            continue
        pod = params["pod_name"]
        if pod not in targets:
            continue
        if unknown == pos["turn"] or (pod in latest and latest[pod][0] == pos["turn"]):
            latest[pod] = (pos["turn"], None)
        else:
            latest[pod] = (pos["turn"], (pos, req, reply))
    for pod, (_, item) in latest.items():
        if not item:
            continue
        try:
            note = _notice(*item)
        except dispatch_review._INVALID:
            continue
        if note and not note["shown"] and not note["multiple_containers"]:
            yield pod, note


def _pending(prefix, plan):
    """Supplement an already validated decision with a reminder, never a proposed edit."""
    batch = prefix[-1]["tool_calls"]
    covered = {item.summary["position"] for item in plan.items}
    targets = {}
    repeated = set()
    for i, req in enumerate(batch, 1):
        if req["function"]["name"] != log_retry.TOOL:
            continue
        params = query_review._object(req["function"]["arguments"])
        if not log_stages._request_service(params):
            return []
        pod = params["pod_name"]
        if pod in targets:
            repeated.add(pod)
        targets[pod] = (i, params)
    check = {
        pod: i
        for pod, (i, params) in targets.items()
        if pod not in repeated and i not in covered and params["exclude_filter"] == "null"
    }
    if not check:
        return []
    history = prefix[:-1]
    offset = sum(len(m.get("tool_calls") or ()) for m in history)
    result = []
    for pod, note in _prior(history, check):
        position = check[pod]
        matched, excluded = note["matched"], note["excluded"]
        result.append(
            {
                "position": position,
                "issued": offset + position,
                "prior": note["issued"],
                "matched": matched,
                "excluded": excluded,
                "advice": (
                    f"先前发出的第 {note['issued']} 个工具请求查询了同名 Pod，返回空页。"
                    f"当时排除前有 {matched:,} 行，其中 {excluded:,} 行被文本 null 排除。"
                    "本次仍排除该文本，结构化字段里的空值也会命中。请核对筛选意图。"
                    "不能据此判断本次是否有数据。"
                ),
            }
        )
    return sorted(result, key=lambda item: item["position"])


def inspect(history):
    """Observe one complete history ending in tool replies. No archive or future turn."""
    try:
        turn, issued = dispatch_review._inventory(history, complete=True)
        last = next(m for m in reversed(history) if m["role"] == "assistant")
        offset = len(issued) - len(last["tool_calls"])
        notices = []
        for position, request, reply in tool_coach._arrivals(history):
            try:
                note = _notice(position, request, reply)
            except dispatch_review._INVALID:
                continue
            if note:
                note["position"] = position["issued"] - offset
                notices.append(note)
        return {"version": 1, "state": "reviewed", "through_turn": turn, "notices": notices}
    except (*dispatch_review._INVALID, StopIteration):
        return {"version": 1, "state": "invalid"}
