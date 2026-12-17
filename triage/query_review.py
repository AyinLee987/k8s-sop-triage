"""Inspect visible Kubernetes tables and jq results independently of their outer tool status.

No queries are executed. Preserve the outer status and recorded usage. A linked
reply can report a failed query, no matching rows, or rows with an unrelated
warning. Never treat any of those cases as an assertion of service health.
"""

from __future__ import annotations

import re

from triage import holmes_io, tool_evidence
from triage.log_pages import reviewed_events

TOOLS = {"kubernetes_jq_query": "jq", "kubernetes_tabular_query": "table"}
ERRORS = ("denied", "jq_index", "jq_iterate", "jq_syntax", "columns", "kind", "selector")
CATEGORIES = ("nonempty", "empty", *ERRORS, "other_stderr", "unknown")
_SCOPE = {"namespace", "field_selector", "label_selector"}
_FIELDS = {
    "jq": _SCOPE | {"kind", "jq_expr"},
    "table": _SCOPE | {"kind", "filter_pattern", "columns"},
}
_KEYS = {
    "jq": {"matches_found", "total_items_processed", "results", "stderr", "scope", "notes"},
    "table": {"count", "header", "rows", "stderr", "scope", "notes"},
}
_FIELD = {"jq": "jq_expr", "table": "columns"}


def _object(value):
    """Require a unique, finite JSON object, including for already-decoded arguments."""
    try:
        obj = holmes_io.parse_object(value) if isinstance(value, str) else value
        if isinstance(obj, dict) and holmes_io._same_json(obj, obj):
            return obj
    except (ValueError, RecursionError):
        pass
    return None


def _valid_query(kind, params):
    return (
        isinstance(params, dict)
        and params.keys() == _FIELDS[kind]
        and all(v is None or isinstance(v, str) for v in params.values())
        and all(params[k] and params[k].strip() for k in ("kind", _FIELD[kind]))
    )


def _matches_scope(kind, params, scope):
    fields = _SCOPE if kind == "table" else _SCOPE | {"api_version", "resource"}
    if not isinstance(scope, dict) or scope.keys() != fields:
        return False
    if params["namespace"] != scope["namespace"]:
        return False
    for key in ("field_selector", "label_selector"):
        if scope[key] != params[key] and not (params[key] == "" and scope[key] is None):
            return False
    return kind == "table" or (
        isinstance(scope["resource"], str)
        and scope["resource"].lower() == params["kind"].lower()
        and isinstance(scope["api_version"], str)
        and bool(scope["api_version"].strip())
    )


def _error(kind, text):
    """Recognize only specific diagnostics at the top level, never query text or a result row."""
    if len(text) > 8192 or ("\n" in text.rstrip() and not text.lower().startswith("jq expression failed")):
        return "other_stderr"
    # A quoted label, user name or selector may itself contain a complete server diagnostic.
    server = re.sub(r'"(?:[^"\\]|\\.)*"', "VALUE", text, flags=re.ASCII)
    single = server.lower().count("error from server (") == 1 and len(text.splitlines()) == 1
    if kind == "table":
        if re.match(r"^error: (invalid array index|array index out of bounds)\b", text, re.IGNORECASE):
            return "columns"
        if re.match(r"^error: the server doesn't have a resource type\b", text, re.IGNORECASE):
            return "kind"
        if single and re.match(
            r"""^error from server \(BadRequest\): (?:[^"'\r\n]*: )?invalid selector(?:$|:)""",
            server,
            re.IGNORECASE,
        ):
            return "selector"
    else:
        if re.match(r"^unable to find resource kind\b", text, re.IGNORECASE):
            return "kind"
        if single and re.match(
            r"""^kubectl get [^"'\r\n]*\bfailed\b[^"'\r\n]*Error from server \(Forbidden\): """
            r"""[^"'\r\n]*\bcannot list resource\b""",
            server,
            re.IGNORECASE,
        ):
            return "denied"
        # A field name or an echoed expression can itself contain diagnostic words.
        # Require the diagnostic at the proper position in the first line.
        lines = text.splitlines()
        prefix = r"^jq expression failed[.:] jq: error"
        if (
            len(lines) >= 2
            and re.match(prefix + r": syntax error\b", lines[0], re.IGNORECASE)
            and re.fullmatch(r"jq: [1-9][0-9]* compile errors?", lines[-1], re.IGNORECASE)
        ):
            return "jq_syntax"
        if len(lines) == 1:
            runtime = prefix + r" \(at <stdin>:[0-9]+\): Cannot "
            if re.match(runtime + r"index string with string\b", text, re.IGNORECASE):
                return "jq_index"
            if re.match(runtime + r"iterate over null\b", text, re.IGNORECASE):
                return "jq_iterate"
    return "other_stderr"


def _classify(kind, params, data):
    if not data or data.keys() != _KEYS[kind] or data["notes"] != []:
        return "unknown"
    rows, count = (data["rows"], data["count"]) if kind == "table" else (data["results"], data["matches_found"])
    if type(count) is not int or not isinstance(rows, list) or len(rows) != count:
        return "unknown"
    if kind == "jq":
        total = data["total_items_processed"]
        if not holmes_io.valid_counter(total) or count > total:
            return "unknown"
    elif (data["header"] is not None and not isinstance(data["header"], str)) or not all(
        isinstance(row, str) and row.strip() for row in rows
    ):
        return "unknown"
    error = data["stderr"]
    if error is not None and not isinstance(error, str):
        return "unknown"
    if error:
        category = "other_stderr" if rows else _error(kind, error)
        # A resource resolution error can be returned without a resolved scope.
        # Attribute it to the call only, never to the intended resource.
        if category == "kind" and data["scope"] is None:
            return category
        if category == "kind" and params is None and data["scope"] == dict.fromkeys(_SCOPE):
            return category
    if not _valid_query(kind, params) or not _matches_scope(kind, params, data["scope"]):
        return "unknown"
    if kind == "table" and (data["header"] is not None or rows or not error):
        columns = params["columns"]
        if not isinstance(data["header"], str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]+:[^,\n]+(?:,\s*[A-Za-z0-9_.-]+:[^,\n]+)*", columns
        ):
            return "unknown"
        names = [part.partition(":")[0].strip() for part in columns.split(",")]
        if len(names) != len(set(names)) or names != data["header"].split():
            return "unknown"
    if error:
        return category
    return "nonempty" if rows else "empty"


def service_scope_params(params, data):
    """Recover omitted optional selectors only when the tool also reports null.

    The caller first verifies the echo with the actual request. Never infer a
    namespace, resource, non-null selector, projection, or an object identity.
    """
    if not isinstance(params, dict) or not isinstance(data, dict):
        return params
    scope = data.get("scope")
    expected = {"services": "v1", "endpointslices": "discovery.k8s.io/v1"}
    resource = params.get("kind")
    if (
        not isinstance(scope, dict)
        or not isinstance(resource, str)
        or resource.lower() not in expected
        or scope.get("api_version") != expected[resource.lower()]
        or params.get("namespace") != "boutique"
    ):
        return params
    missing = {"field_selector", "label_selector"} - params.keys()
    if not missing or not all(key in scope and scope[key] is None for key in missing):
        return params
    restored = {**dict.fromkeys(missing), **params}
    if (
        not _valid_query("jq", restored)
        or not _matches_scope("jq", restored, scope)
        or not tool_evidence.parameters_match("kubernetes_jq_query", restored, params)
    ):
        return params
    return restored


def _read(event, call, request, message, *, mode=None, service_evidence=False, preserve_wire=False):
    name = event["tool"]
    kind = TOOLS[name]
    params = _object(request.get("function", {}).get("arguments"))
    row = {
        "call": event["call"],
        "turn": event["turn"],
        "visible_from": event["visible_from"],
        "kind": kind,
        "args_valid": params is not None,
        "category": "unknown",
    }
    for entry in (message, call):
        code = entry.get("return_code")
        if (
            holmes_io.reported_error(entry.get("error"))
            or (code is not None and (type(code) is not int or code != 0))
            or entry.get("status", "success") != "success"
        ):
            return row, None
    reply = message["content"]
    result = call["result"]
    saved = result.get("data")
    # Classify only the single body visible to the caller. This must also
    # hold for explicit null selectors, which need no scope restoration.
    if service_evidence and kind == "jq":
        from triage import query_arguments

        if not query_arguments.one_text_channel(call, request, message):
            return row, None
    if not isinstance(result.get("params"), dict) or not isinstance(saved, str):
        return row, None
    if params is None and (result["params"] or not reply.startswith("tool_call_metadata=")):
        return row, None
    hint = None
    if mode and kind == "jq":
        from triage import endpoint_feedback

        if mode == endpoint_feedback.MODE:
            hint = endpoint_feedback.advice(params, saved)
    issue, visible = tool_evidence.unpack(reply, params or {}, call["tool_call_id"], name, endpoint_hint=hint)
    if (
        issue
        or tool_evidence.result_problem(call, params or {})
        or (hint is not None and (result.get("images") or saved.replace("\r\n", "\n") != visible))
        or saved.replace("\r\n", "\n").strip() != visible.strip()
    ):
        return row, None
    data = _object(visible)
    sent = params
    if service_evidence and kind == "jq" and reply.startswith(tool_evidence._ECHO):
        restored = service_scope_params(params, data)
        if restored is not params:
            if (
                message.get("name") != name
                or saved.replace("\r\n", "\n") != visible
                or not query_arguments.receipt_consistent(call, request, message)
            ):
                return row, None
            params = restored
    category = row["category"] = _classify(kind, params, data)
    if category == "unknown":
        return row, None
    row["count"] = data["count"] if kind == "table" else data["matches_found"]
    if category in ("other_stderr", "kind"):
        return row, None
    return row, (sent if preserve_wire else params, data)


def _bound_queries(raw, trace):
    """Use a verified scope for classification only. Return exactly the original argument keys."""
    return _linked_queries(raw, trace, service_evidence=True, preserve_wire=True)


def _linked_queries(raw, trace, *, service_evidence=False, preserve_wire=False):
    """Only restore selectors for evidence readers. Drafts keep the original arguments."""
    events = reviewed_events(raw, trace, {}, allow_abstain=True)
    if not events:
        return
    for key, expected in (("num_compactions", 0), ("num_llm_calls", trace["turns"])):
        if key in raw and (not holmes_io.valid_counter(raw[key]) or raw[key] != expected):
            return
    requests, replies = {}, {}
    for message in holmes_io.evidence_history(raw):
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            calls = message.get("tool_calls")
            for req in calls if isinstance(calls, list) else ():
                requests[req["id"]] = req
        elif message.get("role") == "tool":
            replies[message["tool_call_id"]] = message
    for event in events:
        if event["tool"] not in TOOLS or event["status"] != "success":
            continue
        call = raw["tool_calls"][event["call"] - 1]
        cid = call["tool_call_id"]
        yield _read(
            event,
            call,
            requests[cid],
            replies[cid],
            mode=raw.get("endpoint_feedback_mode"),
            service_evidence=service_evidence,
            preserve_wire=preserve_wire,
        )


def assess(raw, trace):
    """One fixed-vocabulary record per successful table/jq call, in original call coordinates."""
    observations = [
        (row, (pair[0], pair[1]["scope"]) if pair else None)
        for row, pair in _linked_queries(raw, trace, service_evidence=True)
    ]
    for row, keys in observations:
        if (
            keys is not None
            and row["category"] in ("jq_index", "jq_iterate", "jq_syntax", "columns")
            and (match := _comparison(row, keys, observations))
        ):
            row["comparison"] = match
    return [row for row, _ in observations]


def _comparison(row, keys, observations):
    """Only an already visible error can have a subsequent one-parameter comparison."""
    params, scope = keys
    field = _FIELD[row["kind"]]
    choices = []
    for other, pair in observations:
        if (
            pair is None
            or other["turn"] < row["visible_from"]
            or other["kind"] != row["kind"]
            or other["category"] != "nonempty"
        ):
            continue
        later, later_scope = pair
        if scope != later_scope or {**params, field: later[field]} != later:
            continue
        choices.append((other, later[field].strip() == params[field].strip()))
    if not choices:
        return None
    # The first result that could have answered this question is the one to show.
    choice, unchanged = min(
        choices, key=lambda pair: (pair[0]["visible_from"], pair[0]["turn"], pair[0]["call"])
    )
    if unchanged:
        return None
    return {key: choice[key] for key in ("call", "turn", "visible_from", "count")} | {"field": field}


TITLES = {
    "denied": "当前身份的资源查询被拒绝",
    "jq_index": "jq 回包提示按字段访问字符串",
    "jq_iterate": "jq 回包提示遍历空值",
    "jq_syntax": "jq 表达式编译失败",
    "columns": "表格列的数组下标无效或越界",
    "kind": "未能识别资源类型",
    "selector": "资源选择器无效",
    "other_stderr": "回包含未分类的提示或警告",
}
ADVICE = {
    "denied": "保留权限缺口，核对已有授权范围内的其他证据。不要用空列表排除故障。",
    "jq_index": "核对字段的实际类型，确认表达式访问的是对象还是字符串。",
    "jq_iterate": "检查待遍历字段是否缺失或为空，单独核对缺值的对象。",
    "jq_syntax": "先用合成输入检查表达式能否解析。",
    "columns": "检查列定义中的数组下标和实际数组长度。",
    "kind": "核对查询参数能否解析，再确认资源类型。当前回包不能证明资源不存在。",
    "selector": "核对标签与字段选择器，区分省略参数、空值和文本 null。",
    "other_stderr": "先核对提示内容。单凭这个字段不能断言查询失败。",
}


def inspect(raw, trace):
    rows = [row for row in assess(raw, trace) if row["category"] in TITLES]
    if not rows:
        return None
    # Several failed attempts may lead to one later result. Present it once.
    groups = {}
    for row in sorted(rows, key=lambda r: (r["visible_from"], r["call"])):
        other = row.get("comparison")
        key = ("later", other["call"]) if other else ("single", row["call"])
        entry = groups.setdefault(key, {"issues": [], "later": other})
        entry["issues"].append({k: v for k, v in row.items() if k != "comparison"})
    return {"version": 1, "groups": list(groups.values())}


def describe(issue):
    title = TITLES[issue["category"]]
    if not issue["args_valid"]:
        title += "，请求参数也无法解析为唯一有效的 JSON 对象"
    return f"调用 #{issue['call']} 在第 {issue['turn']} 轮发出，第 {issue['visible_from']} 轮可见。{title}。"


def later_text(later):
    field = "jq 表达式" if later["field"] == "jq_expr" else "表格列定义"
    return (
        f"对照调用 #{later['call']} 在第 {later['turn']} 轮发出，第 {later['visible_from']} 轮看到 {later['count']} 项返回。"
        f"只有 {field}参数发生变化，实际匹配的对象可能不同。"
    )


def markdown(view):
    lines = ["## 工具返回成功，但查询需要核对", ""]
    for group in view["groups"]:
        for row in group["issues"]:
            lines.append("- " + describe(row))
        if later := group["later"]:
            lines.append("- " + later_text(later))
            lines.append("")
            lines.append("后续返回了内容。查询的含义和当时的资源状态仍可能不同，不能证明原问题已经查清。")
        else:
            lines.extend(["", ADVICE[group["issues"][0]["category"]]])
        lines.append("")
    return "\n".join(lines)
