"""Verify opt-in cart headers before admitting a learning answer. Never trust a reported count."""

from __future__ import annotations

import json

from triage import cart_feedback as feedback
from triage import holmes_io, log_status_run, query_review, tool_evidence, trajectory

MODE = "cart_feedback_mode"
COUNT = "cart_hint_count"
_OTHER = {
    *log_status_run.FIELDS,
    "log_feedback_mode",
    "endpoint_feedback_mode",
    "endpoint_hint_count",
    "coach_feedback_mode",
    "coach_hint_count",
}


def _has_hint(message):
    return (
        isinstance(message, dict)
        and message.get("role") == "tool"
        and tool_evidence.metadata_field(message.get("content"), feedback.KEY)
    )


def marked(data):
    return (
        MODE in data
        or COUNT in data
        or any(
            _has_hint(message)
            for key in ("messages", "conversation_history")
            if isinstance(history := data.get(key), list)
            for message in history
        )
    )


def _require(ok):
    if not ok:
        raise ValueError("unverified cart feedback")


def visible(request, reply):
    """Check one previously issued request and one current reply, without the archive.

    A successful match removes only the known field in a temporary copy.
    An omitted hint on an eligible reply is a conflict, not a clean zero.
    """
    fn = request["function"]
    _require(request["id"] == reply["tool_call_id"] and reply.get("role") == "tool")
    tagged = _has_hint(reply)
    if fn["name"] != feedback.TOOL:
        _require(not tagged)
        return reply, False
    params = query_review._object(fn.get("arguments"))
    clean = reply
    if tagged:
        echo, meta, body = tool_evidence._parts(reply["content"])
        hint = meta.pop(feedback.KEY)
        _require(isinstance(hint, str) and hint)
        content = echo + "\n" + tool_evidence._META + json.dumps(meta) + body
        clean = {**reply, "content": content}
        _require(tool_evidence.only_hint(clean, reply, feedback.KEY, hint))
    choice = feedback.suggest(params, clean, retry=True)
    _require((choice is not None) == tagged)
    if tagged:
        _require(choice[1] == hint)
    return clean, tagged


def evidence(data, messages):
    """Normalize only a verified annotation at its own return. Never consult another reply or the archive."""
    enabled = (
        data.get(MODE) == feedback.MODE and data.get("prompt_version") == "v4" and not _OTHER.intersection(data)
    )
    pending = {}
    output = list(messages)
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            calls = message.get("tool_calls")
            for request in calls if isinstance(calls, list) else ():
                if isinstance(request, dict) and isinstance(cid := request.get("id"), str):
                    pending[cid] = request
        elif message.get("role") == "tool" and isinstance(cid := message.get("tool_call_id"), str):
            request = pending.pop(cid, None)
            fn = request.get("function") if request else None
            if not isinstance(fn, dict) or fn.get("name") != feedback.TOOL:
                continue
            try:
                _require(enabled)
                output[i], _ = visible(request, message)
            except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
                # A missing hint must not look like a legitimate plain reply.
                # Retain the coordinates, but withhold the entire malformed page.
                output[i] = {**message, "content": tool_evidence._META}
    return output


def _verified_count(data):
    calls = data.get("tool_calls", [])
    history = holmes_io.history(data)
    _require(isinstance(calls, list) and not holmes_io.history_conflict(data))
    _require(history and history[-1].get("role") == "assistant")
    turns = sum(m.get("role") == "assistant" for m in history)
    for key, value in (("num_compactions", 0), ("num_llm_calls", turns)):
        _require(key not in data or (holmes_io.valid_counter(data[key]) and data[key] == value))
    if not calls:
        _require(not any(m.get("tool_calls") or m.get("role") == "tool" for m in history))
        return 0
    # A single request, archive and reply in the right order for every ID.
    _require(trajectory.observation_events(data))
    requests = {
        req["id"]: req for m in history if m.get("role") == "assistant" for req in m.get("tool_calls") or []
    }
    replies = {m["tool_call_id"]: m for m in history if m.get("role") == "tool"}
    count = 0
    for call in calls:
        cid = call["tool_call_id"]
        request, reply = requests[cid], replies[cid]
        clean, tagged = visible(request, reply)
        if call["tool_name"] != feedback.TOOL:
            continue
        result = call["result"]
        if result["status"] != "success":
            _require(not tagged)
            continue
        params = query_review._object(request["function"].get("arguments"))
        _require(
            params is not None
            and "params" in result
            and not result.get("images")
            and not tool_evidence.result_problem(call, params, message=clean)
            and clean.get("name") == feedback.TOOL
        )
        issue, body = tool_evidence.unpack(clean["content"], params, cid, feedback.TOOL, require_echo=True)
        _require(
            not issue and isinstance(result.get("data"), str) and body == result["data"].replace("\r\n", "\n")
        )
        count += int(tagged)
    return count


def check(data, mode):
    if mode is None:
        return ("unexpected_cart_feedback_mode" if marked(data) else None), None
    if mode != feedback.MODE or data.get(MODE) != mode or COUNT in data or _OTHER.intersection(data):
        return "unexpected_cart_feedback_mode", None
    if data.get("prompt_version") != "v4":
        return "unexpected_prompt_version", None
    try:
        return None, _verified_count(data)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return "invalid_cart_feedback", None


def check_index(row, mode):
    if mode is None:
        valid = not marked(row)
    elif mode != feedback.MODE or row.get(MODE) != mode or _OTHER.intersection(row):
        valid = False
    elif row.get("error"):
        valid = COUNT not in row
    else:
        valid = (
            row.get("prompt_version") == "v4"
            and holmes_io.valid_counter(row.get(COUNT))
            and holmes_io.valid_counter(row.get("tool_calls"))
            and row[COUNT] <= row["tool_calls"]
        )
    if not valid:
        raise SystemExit("batch parameters changed or inconsistent cart feedback. Choose a new tag")
