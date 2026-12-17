"""Diagnose a narrowly recoverable JSON failure before table or jq execution. No expression evaluation."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from dataclasses import field as private_field

from triage import holmes_io, query_review, tool_evidence

_SLOT = re.compile(r'[,{][ \r\n\t]*"(filter_pattern|label_selector)"[ \r\n\t]*:[ \r\n\t]*\Z')
_VALUE = re.compile(r"([^,}\s]{1,511})[ \r\n\t]*[,}]")
_WORD = r"[a-zA-Z_][a-zA-Z0-9_-]{0,62}"
_FILTER = re.compile(rf"{_WORD}(?:\|{_WORD}){{0,7}}")
_PART = r"[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?"
_LABEL = re.compile(rf"(?:{_PART}/)?{_PART}={_PART}")
_SENTINELS = {"null", "true", "false", "none", "nil", "undefined", "nan", "infinity"}
_INVALID = (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError)


@dataclass(frozen=True)
class Problem:
    field: str
    quoted: str = private_field(repr=False)
    params: dict = private_field(repr=False)


def diagnose(kind, raw):
    """Only wrap a single bare scalar at the decoder's error position. Never fill an absent value."""
    if kind not in ("table", "jq") or not isinstance(raw, str) or len(raw) > 8192:
        return None
    try:
        json.loads(raw)
        return None
    except json.JSONDecodeError as error:
        if error.msg != "Expecting value":
            return None
        pos = error.pos
    except (RecursionError, ValueError):
        return None
    slot = _SLOT.search(raw, 0, pos)
    token = _VALUE.match(raw, pos)
    if not slot or not token:
        return None
    field, value = slot[1], token[1]
    if field == "filter_pattern":
        if (
            kind != "table"
            or not _FILTER.fullmatch(value)
            or any(item.lower() in _SENTINELS for item in value.split("|"))
        ):
            return None
    elif not _LABEL.fullmatch(value):
        return None
    quoted = raw[:pos] + '"' + value + '"' + raw[token.end(1) :]
    params = query_review._object(quoted)
    if (
        not query_review._valid_query(kind, params)
        or params["namespace"] != "boutique"
        or params[field] != value
        or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9.-]{0,127}", params["kind"])
    ):
        return None
    return Problem(field, quoted, params)


def _plain(request, reply):
    name, cid = request["function"]["name"], request["id"]
    return (
        name in query_review.TOOLS
        and isinstance(cid, str)
        and cid.strip()
        and request.get("type", "function") == "function"
        and reply["role"] == "tool"
        and reply["name"] == name
        and reply["tool_call_id"] == cid
        and reply.get("tool_name", name) == name
        and all(
            e.get("images") in (None, []) and e.get("data") in (None, "")
            for e in (request, request["function"], reply)
        )
    )


def _body(request, reply):
    """No echo, no target, no processed objects. Do not treat the error as a resource lookup."""
    if not _plain(request, reply) or not tool_evidence.status_ok(reply, "success"):
        return None
    text, name = reply["content"], request["function"]["name"]
    if not text.startswith(tool_evidence._META):
        return None
    issue, body = tool_evidence.unpack(text, {}, request["id"], name)
    kind = query_review.TOOLS[name]
    data = query_review._object(body)
    if issue or query_review._classify(kind, None, data) != "kind":
        return None
    empty = data["total_items_processed"] == 0 if kind == "jq" else data["header"] is None
    return body if empty else None


_ALTERNATE_CALLS = ("tool_calls", "function_call", "custom")


def _no_other_call(entry):
    return all(entry.get(key) is None for key in _ALTERNATE_CALLS)


def _unambiguous(request, reply):
    """Require one source for the arguments and result, and consistent optional identities."""
    fn = request["function"]
    return (
        request.get("arguments") is None
        and all(part.get("content") in (None, "") for part in (request, fn))
        and fn.get("function") is None
        and reply.get("arguments") is None
        and reply.get("function") is None
        and request.get("type", "function") == fn.get("type", "function") == "function"
        and all(
            _no_other_call(entry)
            and entry.get("tool_call_id", request["id"]) == request["id"]
            and entry.get("name", fn["name"]) == entry.get("tool_name", fn["name"]) == fn["name"]
            and not {"params", "result", "tool_coach_hint", "endpoint_query_hint"}.intersection(entry)
            for entry in (request, fn, reply)
        )
    )


def _single_receipt(call):
    result = call["result"]
    return (
        "params" not in call
        and "result" not in result
        and result.get("name", call["tool_name"]) == call["tool_name"]
        and result.get("role", "tool") == "tool"
        and all(
            _no_other_call(e)
            and e.get("function") is None
            and e.get("arguments") is None
            and "tool_coach_hint" not in e
            and "endpoint_query_hint" not in e
            for e in (call, result)
        )
    )


def one_text_channel(call, request, reply):
    """Allow client result.data and visible reply.content, with no competing text."""
    return all(e.get("content") in (None, "") for e in (request, request["function"], call, call["result"])) and all(
        e.get("data") in (None, "") for e in (call, reply, request, request["function"])
    )


def receipt_consistent(call, request, reply):
    """Bind identities and require one text channel. The caller must still check params, status and body."""
    cid = request["id"]
    name = request["function"]["name"]
    return (
        call["tool_call_id"] == reply["tool_call_id"] == cid
        and call["tool_name"] == name
        and _unambiguous(request, reply)
        and _single_receipt(call)
        and one_text_channel(call, request, reply)
        and not {"params", "arguments", "result"}.intersection(request)
        and not {"arguments", "function"}.intersection(reply)
        and all(
            entry.get("tool_call_id", cid) == cid
            and entry.get("name", name) == entry.get("tool_name", name) == name
            and entry.get("role", "tool") == "tool"
            and entry.get("images") in (None, [])
            for entry in (call, call["result"], reply)
        )
        and all(e.get("images") in (None, []) for e in (request, request["function"]))
    )


# The older no-hint verifier only requires a resource resolution error. A new
# preview additionally needs a diagnostic consistent with an *empty* kind.
_EMPTY_ERRORS = {
    "table": ('error: the server doesn\'t have a resource type ""',),
    "jq": ("Unable to find resource kind", "Unable to find resource kind ''."),
}


def visible(request, reply):
    """Call-local preview. No later observations or client entries enter the proposed edit."""
    try:
        fn = request["function"]
        kind = query_review.TOOLS[fn["name"]]
        problem = diagnose(kind, fn["arguments"])
        if problem and _unambiguous(request, reply) and (body := _body(request, reply)):
            diagnostic = query_review._object(body)["stderr"].rstrip()
            if diagnostic in _EMPTY_ERRORS[kind]:
                return problem
    except _INVALID:
        pass
    return None


def empty_receipt(request, reply, call):
    """Verify an unresolved call independently of whether a repair can be proposed."""
    try:
        args = request["function"]["arguments"]
        if not isinstance(args, str):
            return False
        try:
            json.loads(args)
            return False
        except json.JSONDecodeError:
            pass
        name, cid = request["function"]["name"], request["id"]
        result = call["result"]
        return (
            one_text_channel(call, request, reply)
            and call["tool_name"] == name
            and call["tool_call_id"] == cid
            and call.get("name", name) == name
            and call.get("role", "tool") == "tool"
            and call.get("data") in (None, "")
            and result.get("tool_name", name) == name
            and result.get("tool_call_id", cid) == cid
            and all(e.get("images") in (None, []) for e in (call, result))
            and result.get("params") == {}
            and result.get("status") == "success"
            and isinstance(result.get("data"), str)
            and not tool_evidence.result_problem(call, {}, message=reply)
            and _body(request, reply) == result["data"].replace("\r\n", "\n")
        )
    except _INVALID:
        return False


def confirmed(request, reply, call):
    """Authorize only a visible missing-quote issue with a matching empty-parameter client copy."""
    try:
        return (
            visible(request, reply) is not None
            and _single_receipt(call)
            and empty_receipt(request, reply, call)
        )
    except _INVALID:
        return False


def _position(row):
    return {k: row[k] for k in ("call", "turn", "visible_from")}


def _row(item, proposal, controls):
    earlier, later = [], []
    projection = query_review._FIELD[item["kind"]]
    for other, params in controls:
        if other["kind"] != item["kind"]:
            continue
        exact = holmes_io._same_json(proposal.params, params)
        if other["turn"] < item["visible_from"]:
            if exact:
                earlier.append(other["call"])
            continue
        if exact:
            relation = "exact"
        elif holmes_io._same_json(proposal.params, {**params, projection: proposal.params[projection]}):
            relation = "changed_projection"
        else:
            continue
        later.append({**_position(other), "relation": relation, "category": other["category"]})
    return {
        **_position(item),
        "kind": item["kind"],
        "field": proposal.field,
        "earlier": earlier,
        "later": later,
    }


def _inspect(raw):
    from triage import coach_feedback, grading_feedback, trajectory, turn_replay

    if not holmes_io.supported_tool_prompt(raw) or holmes_io.tool_history_problem(raw):
        raise ValueError("unverified investigation")
    grading_feedback.verified_assignment(raw)
    trace = trajectory.review(raw)
    if trace["state"] not in ("review", "no_flags") or not turn_replay.project(raw, trace)["available"]:
        raise ValueError("unverified investigation")
    messages = holmes_io.evidence_history(raw)
    calls = raw["tool_calls"]
    requests = {r["id"]: r for m in messages if m["role"] == "assistant" for r in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    candidates, controls = [], []
    for row, pair in query_review._linked_queries(raw, trace):
        call = calls[row["call"] - 1]
        cid = call["tool_call_id"]
        request, reply = requests[cid], replies[cid]
        if not _single_receipt(call) or not _unambiguous(request, reply):
            continue
        if row["category"] == "kind" and not row["args_valid"]:
            proposal = visible(request, reply)
            if proposal and empty_receipt(request, reply, call):
                candidates.append((row, proposal))
        elif pair and _plain(request, reply) and coach_feedback.bound(request, reply, call):
            controls.append((row, pair[0]))

    def order(item):
        return item[0]["turn"], item[0]["call"]

    controls.sort(key=order)
    return [_row(row, proposal, controls) for row, proposal in sorted(candidates, key=order)]


def inspect(raw):
    """Keep an invalid investigation distinct from a valid one with no supported error."""
    try:
        return {"version": 1, "state": "ready", "rows": _inspect(raw)}
    except _INVALID:
        return {"version": 1, "state": "abstain", "rows": []}


def _position_text(row):
    return f"#{row['call']} 第 {row['turn']} 轮发出，第 {row['visible_from']} 轮可见"


def markdown(view):
    lines = ["## 查询参数复核", ""]
    if view["state"] != "ready":
        return "\n".join([*lines, "轨迹无法核验，跳过查询参数复核。", ""])
    if not view["rows"]:
        return "\n".join([*lines, "没有核实到符合条件的漏引号请求。", ""])
    lines.extend(["原参数无法解析，归档参数为空。仅预览补双引号，未执行查询。", ""])
    replies = {}
    for row in view["rows"]:
        kind = "表格" if row["kind"] == "table" else "jq"
        lines.append(f"- {_position_text(row)}。只给{kind}查询的 `{row['field']}` 值补双引号。")
        if row["earlier"]:
            numbers = "、".join(f"#{n}" for n in row["earlier"])
            lines.append(f"  - {numbers} 已在错误可见前发出，参数与修正稿一致，不能计作响应。")
        if not row["later"]:
            lines.append("  - 未核实到可对照的后续请求。")
        for later in row["later"]:
            _, references = replies.setdefault(later["call"], (later, []))
            change = "表格列定义" if row["kind"] == "table" else "jq 表达式"
            relation = "参数与修正稿完全一致" if later["relation"] == "exact" else f"另改了{change}"
            references.append(f"  - 对照 #{row['call']}，{relation}。")
    if replies:
        lines.extend(["", "后续回包只作对照。返回数据不能证明目标信息已找到。", ""])
    categories = {**query_review.TITLES, "empty": "结果为空", "nonempty": "结果非空"}
    for reply, references in sorted(
        replies.values(), key=lambda pair: (pair[0]["visible_from"], pair[0]["call"])
    ):
        result = categories.get(reply["category"], "结果待核实")
        lines.extend([f"- {_position_text(reply)}，{result}。", *references])
    return "\n".join(lines) + "\n"
