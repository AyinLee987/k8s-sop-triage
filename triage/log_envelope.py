"""Review nested fetch_pod_logs arguments without normalizing the original request."""

from __future__ import annotations

import json

from triage import (
    holmes_io,
    log_severity,
    log_stages,
    query_arguments,
    query_review,
    tool_evidence,
)

_TOOL = "fetch_pod_logs"
_FIELDS = log_stages._FIELDS
_INVALID = (
    TypeError,
    ValueError,
    AttributeError,
    KeyError,
    RecursionError,
    OverflowError,
)
INVALID_JSON = (
    "日志工具的参数不是有效 JSON。先核对引号、分隔符和值。"
    "即使回包提示缺少命名空间，也应先检查整个参数对象，不要猜测缺失值。"
)


def invalid_json(text):
    """Report a parser error, not schema, duplicate-key or resource-limit disagreements."""
    return syntax_location(text) is not None


def syntax_location(text):
    """First failure position in the argument string, without leaking the offending text."""
    # Deep input can raise either JSONDecodeError or RecursionError depending on the interpreter.
    if not isinstance(text, str) or log_severity._too_deep(text):
        return None
    try:
        json.loads(text)
    except json.JSONDecodeError as error:
        return error.lineno, error.colno
    except (ValueError, OverflowError, RecursionError):
        pass
    return None


ADVICE = {
    "nested_conflict": (
        "日志请求同时有顶层字段和嵌套 arguments，二者不一致。核实目标和窗口，只保留一组明确参数。"
        "不能假定工具会使用内层值。"
    ),
    "nested_ambiguous": "日志参数含额外的 arguments，无法确认完整且一致的参数组。请核对原意后只提交顶层字段。",
    "nested_repeat": (
        "嵌套的 arguments 重复了同一组日志参数。先前或同批已有同参数请求。"
        "额外字段可能影响重复检查，请先核对结果和是否确需刷新。"
    ),
}


def _complete(params):
    """Only the full, ordinary seven-field log request. Never infer defaults."""
    if not params or params.keys() != _FIELDS:
        return False
    if type(params["limit"]) is not int or params["limit"] <= 0:
        return False
    return all(
        isinstance(params[k], str) and params[k].strip()
        for k in ("namespace", "pod_name")
    ) and all(
        params[k] is None or isinstance(params[k], str) for k in _FIELDS - {"limit"}
    )


def classify(params):
    if not params or "arguments" not in params:
        return None
    outer = {k: v for k, v in params.items() if k != "arguments"}
    inner = query_review._object(params["arguments"])
    if not _complete(outer) or not _complete(inner):
        return "nested_ambiguous"
    return "redundant" if holmes_io._same_json(inner, outer) else "nested_conflict"


def _flat(params):
    if _complete(params):
        return params
    if classify(params) == "redundant":
        return {k: v for k, v in params.items() if k != "arguments"}
    return None


def warning(params, number, messages, issued):
    """Only a conflict, an unclear request or a visible duplicate warrants intervention."""
    kind = classify(params)
    if not kind:
        return None
    if kind != "redundant":
        return kind, []
    flat = _flat(params)
    prior, sibling = [], False
    offset = len(issued) - len(messages[-1]["tool_calls"])
    for message in messages:
        for request in message.get("tool_calls") or ():
            fn = request["function"]
            n = issued[request["id"]]
            if n == number or fn["name"] != _TOOL:
                continue
            other = _flat(query_review._object(fn["arguments"]))
            if other and holmes_io._same_json(other, flat):
                if n <= offset:
                    prior.append(n)
                else:
                    sibling = True
    return ("nested_repeat", prior) if prior or sibling else None


def _key(params):
    if _complete(params) and log_stages._scope(params):
        return tuple(params[k] for k in sorted(_FIELDS))
    return None


def earlier_identical(messages, issued):
    """Index only already returned, fully echoed queries. The result need not be an empty page."""
    pending = {}
    for req in messages[-1]["tool_calls"]:
        fn = req["function"]
        if fn["name"] == _TOOL and (key := _key(query_review._object(fn["arguments"]))):
            pending.setdefault(key, []).append(issued[req["id"]])
    if not pending:
        return {}
    earlier, matches = {}, {}
    for message in messages[:-1]:
        for req in message.get("tool_calls") or ():
            fn = req["function"]
            if fn["name"] == _TOOL:
                params = query_review._object(fn["arguments"])
                key = _key(params)
                if key in pending:
                    earlier[req["id"]] = (key, params)
        if message["role"] != "tool" or message.get("name") != _TOOL:
            continue
        cid = message["tool_call_id"]
        if cid not in earlier or not any(
            tool_evidence.status_ok(message, state) for state in ("no_data", "success")
        ):
            continue
        key, params = earlier[cid]
        issue, body = tool_evidence.unpack(
            message.get("content"), params, cid, _TOOL, require_echo=True
        )
        if issue is None and body:
            for number in pending[key]:
                matches[number] = max(matches.get(number, 0), issued[cid])
    return matches


def bound_copy(call, request, reply):
    """Separate audit of an exact duplicate. Never treat the original wire echo as identical."""
    try:
        fn = request["function"]
        if fn["name"] != _TOOL or not query_arguments.receipt_consistent(
            call, request, reply
        ):
            return False
        params = holmes_io.parse_object(fn["arguments"])
        if classify(params) != "redundant":
            return False
        outer = _flat(params)
        saved = call["result"]
        if not holmes_io._same_json(saved["params"], outer):
            return False
        if tool_evidence.result_problem(call, outer, message=reply):
            return False
        issue, body = tool_evidence.unpack(
            reply["content"], outer, request["id"], _TOOL, require_echo=True
        )
        return (
            issue is None
            and isinstance(saved.get("data"), str)
            and bool(body)
            and body == saved["data"].replace("\r\n", "\n")
        )
    except _INVALID:
        return False
