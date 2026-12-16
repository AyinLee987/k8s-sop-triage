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


def visible(request, reply):
    """Call-local preview. No later observations or client entries enter the proposed edit."""
    try:
        fn = request["function"]
        problem = diagnose(query_review.TOOLS[fn["name"]], fn["arguments"])
        if problem and _body(request, reply) is not None:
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
            call["tool_name"] == name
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

    if raw.get("prompt_version") != "v4" or holmes_io.problem(raw):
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
