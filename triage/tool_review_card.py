"""Closed-vocabulary, local second-look cards for one batch of already detected tool issues."""

from __future__ import annotations

import json

from triage import endpoint_query, query_arguments, query_review, tool_coach

_CODES = {
    "logs": {"log_unquoted", "log_missing_value"},
    "table": {"columns", "selector", "query_unquoted"},
    "jq": {"jq_index", "jq_iterate", "jq_syntax", "query_unquoted"},
}
_FIELDS = {
    "logs": {"filter", "exclude_filter", "start_time", "end_time"},
    "table": {"filter_pattern", "label_selector"},
    "jq": {"label_selector"},
}
_TABLE = {"container_index", "service_columns", "service_label"}
_INSTRUCTION = (
    "只复核已经发现的查询问题。按顺序逐项指出需要检查的字段和仍缺的证据。"
    "同一项可能有多个问题。没有足够依据时说明未知。不要执行查询、给出具体参数或判断业务根因。"
)


def _require(ok):
    if not ok:
        raise ValueError("cannot verify a local tool review card")


def _shape(req):
    obj = query_review._object(req["function"]["arguments"])
    if not obj or obj["kind"].lower() != "endpointslices":
        return {}
    try:
        shape = endpoint_query._projection(obj["jq_expr"])
    except ValueError:
        return {}
    _require(shape.address_index in (None, "direct", "nested"))
    _require(shape.port_access in (None, "plain", "optional", "required"))
    return {
        "address_index": shape.address_index,
        "endpoint_ports": shape.port_access,
        # A label is not a readiness predicate. Report only the original field shape.
        "addresses_labeled_ready": shape.ready_addresses
        or bool(endpoint_query._IP.fullmatch(shape.fields.get("ready", ""))),
    }


def _entry(summary, req, *, shapes):
    name = req["function"]["name"]
    kind = "logs" if name == "fetch_pod_logs" else query_review.TOOLS[name]
    code = summary["code"]
    _require(code in _CODES[kind])
    row = {"tool": kind, "diagnostic": code}
    if code in ("log_unquoted", "log_missing_value", "query_unquoted"):
        field = summary["field"]
        _require(field in _FIELDS[kind])
        row["field"] = field
    if code == "query_unquoted":
        row["already_requested"] = bool(summary["already_issued"])
    if shapes and code == "columns" and summary.get("issue"):
        _require(summary["issue"] in _TABLE)
        row["projection"] = summary["issue"]
    if shapes and code in ("jq_index", "jq_iterate"):
        row.update(_shape(req))
    return row


def _items(messages):
    advice = tool_coach.advise(messages) + tool_coach.advise_query_arguments(messages)
    if not advice:
        return ()
    arrivals = {pos["issued"]: (pos, req, reply) for pos, req, reply in tool_coach._arrivals(messages)}
    by_issue = {a.summary["issued"]: a for a in advice}
    _require(len(advice) == len(by_issue) <= 32 and by_issue.keys() <= arrivals.keys())
    result = []
    for i, a in sorted(by_issue.items()):
        pos, req, reply = arrivals[i]
        _require(all(a.summary[k] == v for k, v in pos.items()))
        _require(query_arguments._unambiguous(req, reply))
        result.append((a, req, reply))
    return tuple(result)


def _project(items, *, shapes):
    _require(type(shapes) is bool)
    return {
        "version": 1,
        "issues": [_entry(a.summary, req, shapes=shapes) for a, req, _ in items],
    }


def card(messages, *, shapes=True):
    """Accept only the current prefix. Do not expose IDs, positions, raw text, edits or later evidence."""
    try:
        items = _items(messages)
        return _project(items, shapes=shapes) if items else None
    except tool_coach._INVALID:
        return None


def _prompt(data):
    return _INSTRUCTION + "\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def prompt(messages, *, shapes=True):
    """Recompute from source messages. Never accept an arbitrary card as a prompt."""
    data = card(messages, shapes=shapes)
    return _prompt(data) if data else None
