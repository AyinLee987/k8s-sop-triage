"""Opt-in, single-completion evidence notes. Never persist modified tool messages."""

from __future__ import annotations

from copy import deepcopy

from triage import decision_filters, decision_status, dispatch_review, holmes_io

_MARK = "【本次日志核对】"
_REPLY_FIELDS = {"role", "name", "tool_call_id", "content", "token_count", "status", "error", "return_code"}


def _origin(page):
    matched = page["matched"]
    fact = (
        f"文本筛选先命中 {matched} 行，又排除了全部 {matched} 行。"
        if matched
        else "包含条件本次命中 0 行，没有实际删掉匹配行。"
    )
    return (
        f"第 {page['turn']} 轮发出 #{page['issued']} 的排除条件覆盖了全部包含条件。"
        + fact
        + "仅改时间窗仍会返回空页。请核对两项筛选的目的，不能据此排除异常。"
    )


def _status(page):
    hidden = page["available"] - page["shown"]
    tail = f"另有 {hidden} 行未展示，内容未知。" if hidden else ""
    return (
        f"若目标是查 HTTP 500，第 {page['turn']} 轮发出 #{page['issued']} 展示的 {page['shown']} 行中，"
        "数字 500 只出现在时间戳、请求编号或耗时中。" + tail + "请核对请求完成行的状态字段。"
    )


def _changes(history, turn, issued):
    # Do not accept a caller's diagnosis, a previous display, or the next model choice.
    notes = {}
    for row in decision_filters.latest(history, turn + 1):
        if row["state"] == "origin" and row["turn"] == turn:
            notes[row["issued"]] = _origin(row)
    for page in decision_status.collect(history):
        if page["turn"] == turn:
            dispatch_review._require(page["issued"] not in notes)
            notes[page["issued"]] = _status(page)
    if not notes:
        return {}
    edits = {}
    for index in range(len(history) - 1, -1, -1):
        msg = history[index]
        if msg["role"] != "tool":
            break
        number = issued[msg["tool_call_id"]]
        if number in notes:
            dispatch_review._require(msg.keys() <= _REPLY_FIELDS)
            edits[index] = "\n\n" + _MARK + notes.pop(number)
    dispatch_review._require(not notes)
    return edits


def _prepare(history, max_added_bytes):
    """Only for a fresh observer's verified _completed callback. None keeps the ordinary path."""
    if type(max_added_bytes) is not int or max_added_bytes <= 0:
        return None
    turn, issued = dispatch_review._inventory(history, complete=True)
    if not holmes_io._same_json(history, history) or any(
        "token_count" in m and not holmes_io.valid_counter(m["token_count"]) for m in history
    ):
        return None
    if any(_MARK in str(m.get("content", "")) for m in history):
        return None
    edits = _changes(history, turn, issued)
    if not edits or sum(len(t.encode("utf8")) for t in edits.values()) > max_added_bytes:
        return None
    copy = deepcopy(history)
    for i, suffix in edits.items():
        copy[i]["content"] += suffix
        copy[i].pop("token_count", None)
    return {"through_turn": turn, "messages": copy}
