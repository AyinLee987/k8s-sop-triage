"""Offer local, unexecuted repair previews from the latest visible tool replies.

Only the message prefix enters this module. Issued numbers count requests
in assistant order. They need not match positions in a saved tool archive.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    endpoint_repair,
    holmes_io,
    log_arguments,
    query_arguments,
    query_review,
    table_columns,
    table_literals,
    tool_evidence,
    tool_localization,
    turn_replay,
)


@dataclass(frozen=True)
class Advice:
    """Only summary can be shared. The proposed parameters may include private values."""

    summary: dict
    params: dict | None = field(default=None, repr=False)


def _require(ok):
    if not ok:
        raise ValueError("invalid message prefix")


_PAUSED = frozenset(
    ("pending_frontend", "pending_approval", "approval_token", "pending_approvals", "pending_frontend_tool_calls")
)


def _arrivals(messages, *, latest_only=True):
    """Keep old pending calls for delayed replies. Never borrow another reply's data."""
    _require(isinstance(messages, (list, tuple)))
    pending, seen, arrivals = {}, set(), []
    turn = 0
    for msg in messages:
        _require(isinstance(msg, dict) and _PAUSED.isdisjoint(msg))
        _require(msg.get("function_call") is None and msg.get("custom") is None)
        role = msg["role"]
        batch = msg.get("tool_calls")
        if role == "tool":
            cid = msg["tool_call_id"]
            _require(batch is None and isinstance(cid, str) and cid in pending)
            issued, sent, req = pending.pop(cid)
            position = {"issued": issued, "turn": sent, "visible_from": turn + 1}
            arrivals.append((position, req, msg))
            continue
        if latest_only:
            arrivals.clear()
        if role != "assistant":
            _require(role in ("system", "developer", "user") and batch is None)
            continue
        turn += 1
        _require(batch is None or isinstance(batch, list))
        for req in batch or ():
            cid = req["id"]
            _require(isinstance(cid, str) and cid.strip() and cid not in seen)
            _require(req.get("type", "function") == "function" and isinstance(req["function"], dict))
            _require(all(_PAUSED.isdisjoint(part) for part in (req, req["function"])))
            name = req["function"]["name"]
            _require(isinstance(name, str) and name.strip())
            seen.add(cid)
            pending[cid] = (len(seen), turn, req)
    return sorted(arrivals, key=lambda row: row[0]["issued"])


def _log(position, req, reply):
    content = reply.get("content")
    if not (
        reply.get("name", "fetch_pod_logs") == "fetch_pod_logs"
        and isinstance(content, str)
        and content.startswith(tool_evidence._META)
        and tool_evidence.agrees_with_error(reply, log_arguments._MISSING)
        and log_arguments._namespace_reply(content, req["id"])
        and (problem := log_arguments.diagnose(req["function"]["arguments"]))
    ):
        return None
    if problem.quoted is None:
        return Advice(
            {**position, "code": "log_missing_value", "field": problem.key, "action": "manual", "edits": []}
        )
    return Advice(
        {
            **position,
            "code": "log_unquoted",
            "field": problem.key,
            "action": "preview",
            "edits": ["quote_value"],
        },
        problem.params,
    )


def _query(position, req, reply, replay_mode, service_evidence):
    fn = req["function"]
    name = fn["name"]
    kind = query_review.TOOLS[name]
    params = query_review._object(fn["arguments"])
    if reply.get("name") != name or not params or params.get("namespace") != "boutique":
        return None
    if not query_review._valid_query(kind, params):
        if kind != "jq" or not service_evidence:
            return None
        from triage import service_projection

        # Bind the actual omitted-key echo before trusting a null in the
        # resolved scope. Only classification sees a recovered key.
        pair = service_projection.visible_jq(req, reply, replay_mode=replay_mode)
        if not pair:
            return None
        checked, data = pair
        if not query_review._valid_query(kind, checked):
            return None
    else:
        state, body = turn_replay.visible_body(params, reply, name, replay_mode=replay_mode)
        if state != "verified":
            return None
        data = query_review._object(body)
        checked = params
    code = query_review._classify(kind, checked, data)
    if code not in ("columns", "selector", "jq_index", "jq_iterate", "jq_syntax"):
        return None
    plan = None
    if code in ("jq_index", "jq_iterate"):
        row = {**position, "call": position["issued"], "kind": kind, "category": code}
        plan = endpoint_repair._candidate(row, params, data)
    issue = plan.summary["issue"] if plan else None
    if not tool_localization._basis(code, (params, data), issue):
        return None
    summary = {**position, "code": code, "action": "manual", "edits": []}
    if plan and plan.params is not None and plan.summary["action"] == "draft":
        summary.update(action="preview", edits=plan.summary["edits"], review_ready=plan.summary["review_ready"])
        return Advice(summary, plan.params)
    if code == "columns" and (columns := table_columns._plan(params, data)):
        issue, selected, comparison, _ = columns
        draft = table_columns.preview(issue, comparison)
        summary.update(issue=issue, columns=selected)
        if draft is not None:
            summary.update(action="preview", edits=[issue])
        return Advice(summary, draft)
    return Advice(summary)


def _one(position, req, reply, replay_mode, service_evidence):
    if service_evidence and any(part.get("content") not in (None, "") for part in (req, req["function"])):
        return None
    if any(
        entry.get("images") not in (None, []) or entry.get("data") not in (None, "")
        for entry in (req, req["function"], reply)
    ):
        return None
    name = req["function"]["name"]
    if name == "fetch_pod_logs":
        return _log(position, req, reply)
    if name in query_review.TOOLS:
        return _query(position, req, reply, replay_mode, service_evidence)
    return None


_INVALID = (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError)


def advise(messages, *, replay_mode=None, service_evidence=True) -> tuple[Advice, ...]:
    """Inspect the trailing group of replies at a decision boundary, once per decision.

    Broken chronology invalidates the whole prefix. A malformed body can only
    suppress its own suggestion. An empty tuple never certifies a healthy run.
    The two pinned coach serializers explicitly keep their original argument contract.
    """
    if type(service_evidence) is not bool:
        return ()
    try:
        arrivals = _arrivals(messages)
    except _INVALID:
        return ()
    suggestions = []
    for position, req, reply in arrivals:
        try:
            if item := _one(position, req, reply, replay_mode, service_evidence):
                suggestions.append(item)
        except _INVALID:
            continue
    return tuple(suggestions)


def _compact_service(name, params):
    """Only apply this distinction to independently verified jq diagnostics."""
    return (
        name == "kubernetes_jq_query"
        and isinstance(params, dict)
        and isinstance(params.get("kind"), str)
        and params["kind"].lower() in ("services", "endpointslices")
        and not {"label_selector", "field_selector"} <= params.keys()
    )


def local_service_offer(request, reply):
    """A compact, locally checked diagnostic never establishes exposure to a legacy hint."""
    fn = request["function"]
    if not _compact_service(fn["name"], query_review._object(fn["arguments"])):
        return None
    pair = [{"role": "assistant", "tool_calls": [request]}, reply]
    items = advise(pair)
    if len(items) != 1 or items[0].summary["code"] not in ("jq_index", "jq_iterate", "jq_syntax"):
        return None
    return items[0]


def _issued_matches(messages, name, params):
    """Count requests, even pending or failed ones. A match cannot certify success."""
    matches = []
    issued = 0
    for msg in messages:
        if msg["role"] != "assistant":
            continue
        for req in msg.get("tool_calls") or ():
            issued += 1
            fn = req["function"]
            if fn["name"] == name and holmes_io._same_json(params, query_review._object(fn.get("arguments"))):
                matches.append(issued)
    return matches


def advise_query_arguments(messages) -> tuple[Advice, ...]:
    """Separate from v1. Never require a later response or suggest repeating an identical request."""
    try:
        arrivals = _arrivals(messages)
    except _INVALID:
        return ()
    suggestions = []
    for position, req, reply in arrivals:
        problem = query_arguments.visible(req, reply)
        if problem is None:
            continue
        name = req["function"]["name"]
        matches = _issued_matches(messages, name, problem.params)
        summary = {
            **position,
            "code": "query_unquoted",
            "kind": query_review.TOOLS[name],
            "field": problem.field,
            "action": "verify" if matches else "preview",
            "edits": [] if matches else ["quote_value"],
            "already_issued": matches,
        }
        suggestions.append(Advice(summary, None if matches else problem.params))
    return tuple(suggestions)


def _filter(position, req, reply):
    fn = req["function"]
    name = fn["name"]
    if (
        query_review.TOOLS.get(name) != "table"
        or reply.get("name") != name
        or not query_arguments._unambiguous(req, reply)
        or any(
            entry.get("images") not in (None, []) or entry.get("data") not in (None, "")
            for entry in (req, fn, reply)
        )
    ):
        return None
    params = query_review._object(fn["arguments"])
    if not query_review._valid_query("table", params):
        return None
    state, body = turn_replay.visible_body(params, reply, name)
    if state != "verified":
        return None
    category = query_review._classify("table", params, query_review._object(body))
    if not table_literals.empty_filter(params, category):
        return None
    return Advice(
        {
            **position,
            "code": "literal_filter",
            "literal_label": params["label_selector"] == "null",
            "action": "verify",
            "edits": [],
        }
    )


def advise_table_filters(messages) -> tuple[Advice, ...]:
    """A warning about an empty display. No retry, pattern evaluation or selector change."""
    try:
        arrivals = _arrivals(messages)
    except _INVALID:
        return ()
    suggestions = []
    for position, req, reply in arrivals:
        try:
            if item := _filter(position, req, reply):
                suggestions.append(item)
        except _INVALID:
            continue
    return tuple(suggestions)


def describe(item):
    """Render a fixed instruction, without logging tool inputs or reply text."""
    row = item.summary
    if row["code"] == "literal_filter":
        label = "标签条件还要求对象含有名为 null 的键。" if row["literal_label"] else ""
        return (
            "空表只表示筛选后没有行。文本条件只保留含小写 null 的行，筛选前的行数未知。"
            + label
            + "请核实筛选意图。"
        )
    if row["code"] == "query_unquoted":
        if row["already_issued"]:
            return f"补齐 {row['field']} 引号后的同参数请求已发出。先核实回包，不重复发送。"
        return f"请求参数无法解析。只给 {row['field']} 的值补双引号，保留其余字段，核对查询范围。"
    if "columns" in row:
        return table_columns.describe({**row, "later": []})
    if row["code"] == "log_unquoted":
        return f"只给 {row['field']} 的值加双引号，保留时间、对象和筛选范围。"
    if row["code"] == "log_missing_value":
        return f"缺少 {row['field']} 的值，先核实筛选意图。"
    if row["action"] == "preview":
        return endpoint_repair.describe({**row, "action": "draft"})
    return query_review.ADVICE[row["code"]]
