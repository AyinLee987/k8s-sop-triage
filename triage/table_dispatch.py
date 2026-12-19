"""Review lost columns and repeated container indices at the next dispatch boundary. Never run or rewrite a request."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from triage import (
    holmes_io,
    query_arguments,
    query_review,
    table_columns,
    tool_coach,
    turn_replay,
)

_TABLE = "kubernetes_tabular_query"
_INVALID = (TypeError, ValueError, AttributeError, KeyError, IndexError, OverflowError, RecursionError)


@dataclass(repr=False)
class _Query:
    issued: int
    turn: int
    request: dict
    params: dict
    reply: dict | None = None

    @property
    def scope(self):
        # Normalize only to detect possible competing calls. Require exact parameters for a proposal.
        return _scope(self.params)


def _scope(params):
    return (
        params["kind"].lower(),
        params["namespace"],
        *(params[k] or "" for k in ("field_selector", "label_selector", "filter_pattern")),
    )


def _inventory(messages, *, skip_other_namespaces=False):
    """Validate ordering and identities, keeping only completed prior batches and the pending final batch."""
    tool_coach._arrivals(messages)
    queries = []
    turn = issued = 0
    pending = {}
    for message in messages:
        if message["role"] == "tool":
            entry = pending.pop(message["tool_call_id"])
            if entry is not None:
                entry.reply = message
            continue
        if pending:
            raise ValueError("interrupted batch")
        if message["role"] != "assistant":
            continue
        turn += 1
        for req in message.get("tool_calls") or ():
            issued += 1
            fn = req["function"]
            cid = req["id"]
            pending[cid] = None
            if fn["name"] != _TABLE:
                continue
            args = fn["arguments"]
            params = query_review._object(args)
            if skip_other_namespaces and isinstance(args, str):
                # Opt-in retrospective review only. An otherwise valid table in
                # a different explicit namespace cannot compete for this retry.
                from triage import decision_columns

                namespace = params.get("namespace") if params else None
                if (
                    isinstance(namespace, str)
                    and namespace != "boutique"
                    and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", namespace)
                    and decision_columns.table_args(req)
                ):
                    continue
            if (
                not isinstance(args, str)
                or not query_review._valid_query("table", params)
                or not query_arguments._unambiguous(req, {})
                or fn.get("type", "function") != "function"
                or any(
                    e.get("data") not in (None, "") or e.get("images") not in (None, []) for e in (req, fn)
                )
            ):
                raise ValueError("uncertain competing table")
            entry = _Query(issued, turn, req, params)
            pending[cid] = entry
            if params["namespace"] == "boutique":
                queries.append(entry)
    return turn, queries


def _diagnostic(entry):
    reply = entry.reply
    if (
        not reply
        or reply.get("name") != _TABLE
        or not query_arguments._unambiguous(entry.request, reply)
        or reply.get("data") not in (None, "")
        or reply.get("images") not in (None, [])
    ):
        return None
    state, text = turn_replay.visible_body(entry.params, reply, _TABLE)
    if state != "verified":
        return None
    body = query_review._object(text)
    if query_review._classify("table", entry.params, body) != "columns":
        return None
    return table_columns._plan(entry.params, body)


def _match(entry, params):
    """Return a known column drop or the position of the same index in the next projection."""
    result = _diagnostic(entry)
    if not result:
        return None
    issue, positions, draft, reduced = result
    if holmes_io._same_json(params, reduced):
        return issue, positions, draft, False
    if issue != "container_index":
        return None
    # Use exact selectors, even when the broader competition check normalizes "" to null.
    if not holmes_io._same_json(params, {**entry.params, "columns": params["columns"]}):
        return None
    current = table_columns._columns(params)
    if current and current[0] == issue:
        return issue, current[1], None, True
    return None


def _retry_note(positions, filtered):
    note = (
        f"本次第 {positions[0]} 列仍按序号读取第二个容器的镜像。"
        "上次至少一个对象只有一个普通容器。快照可能已变化，请先按对象核对容器数量、名称和镜像。"
    )
    if filtered:
        note += "文本筛选作用于整行，改列时请核对匹配的对象。"
    return note


def loss_check(history, params):
    """Recheck a quote edit even if a competing request prevents a separate proposal.

    history ends just before the pending batch. An unrelated sibling, an already issued fix
    or an ambiguous control must not make a quote-only edit look sufficient.
    """
    try:
        _, queries = _inventory(history)
    except _INVALID:
        return (), "无法核对先前的表格请求，请先确认列和筛选条件。"
    same = [q for q in queries if q.scope == _scope(params)]
    if not same:
        return None
    latest = [q for q in same if q.turn == same[-1].turn]
    match = next((m for q in latest if (m := _match(q, params))), None)
    if not match:
        return None
    if len(latest) > 1:
        return (), "上一批同范围表格有多个候选，请逐项核对列和下标。"
    if match[3]:
        return (latest[0].issued,), _retry_note(match[1], table_columns.needs_filter_check(params))
    note = "此次还会删去原先报错的列。请先核对所需字段。"
    if table_columns.needs_filter_check(params):
        note += table_columns.FILTER_NOTE
    return (latest[0].issued,), note


def _assess(current, previous):
    if not previous:
        return None
    last = previous[-1]
    if len(previous) > 1 and previous[-2].turn == last.turn:
        return None
    result = _match(last, current.params)
    if not result:
        return None
    issue, positions, draft, retry = result
    # Only suppress redundant proposals. The retry notice never suggests sending a projection.
    if not retry and any(
        item.params["columns"] in {current.params["columns"], draft["columns"] if draft else None}
        for item in previous
    ):
        return None
    draft = table_columns.preview(issue, draft)
    filtered = table_columns.needs_filter_check(current.params)
    if filtered:
        # Text filters match the rendered row. Restoring columns can change the matching set.
        draft = None
    return table_columns.Proposal(
        {
            "issued": current.issued,
            "turn": current.turn,
            "prior_issued": last.issued,
            "visible_from": last.turn + 1,
            "issue": issue,
            **({"retry": True} if retry else {}),
            "columns": positions,
            "text_filter": filtered,
            "action": "preview" if draft else "verify",
        },
        draft,
    )


def plan(messages) -> tuple[table_columns.Proposal, ...]:
    """Only the prefix through the current assistant turn. No archive positions or results are inputs."""
    try:
        if not messages or messages[-1].get("role") != "assistant":
            return ()
        turn, queries = _inventory(messages)
        previous, batch = defaultdict(list), defaultdict(list)
        for entry in queries:
            group = batch if entry.turn == turn else previous
            group[entry.scope].append(entry)
        return tuple(
            choice
            for scope, current in batch.items()
            if len(current) == 1 and (choice := _assess(current[0], previous[scope]))
        )
    except _INVALID:
        return ()


def describe(summary):
    if summary.get("retry"):
        return _retry_note(summary["columns"], summary["text_filter"])
    detail = table_columns.describe({**summary, "later": []})
    note = "本次请求删掉了原先报错的列。" + detail
    if summary["text_filter"]:
        return note + table_columns.FILTER_NOTE
    if summary["action"] == "preview":
        return note + "如仍需要这些字段，可预览保留列顺序和别名的修正稿。"
    return note


def checks(messages, indices):
    """Replay one decision at a time. Map only frozen positions to their local archive numbers."""
    issued, notices = [], []
    for pos, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        batch = message.get("tool_calls") or []
        issued.extend(req["id"] for req in batch)
        if any(req["function"]["name"] == _TABLE for req in batch):
            notices.extend(p.summary for p in plan(messages[: pos + 1]))
    return [
        {
            **summary,
            "call": indices[issued[summary["issued"] - 1]],
            "prior_call": indices[issued[summary["prior_issued"] - 1]],
        }
        for summary in notices
    ]
