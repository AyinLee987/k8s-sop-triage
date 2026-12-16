"""Verify one tool-coach assignment. Do not count a hint until the client agrees with the dialogue."""

from __future__ import annotations

import json

from triage import (
    cart_experiment,
    endpoint_experiment,
    holmes_io,
    log_arguments,
    query_review,
    tool_coach,
    tool_evidence,
    trajectory,
)
from triage import coach_feedback as feedback

MODE = "coach_feedback_mode"
COUNT = "coach_hint_count"
_OTHER = {
    "log_feedback_mode",
    cart_experiment.MODE,
    cart_experiment.COUNT,
    endpoint_experiment.MODE,
    endpoint_experiment.COUNT,
}


def _require(ok):
    if not ok:
        raise ValueError("unverified coach feedback")


def _leaked(data):
    if feedback.KEY in data:
        return True
    calls = data.get("tool_calls")
    return isinstance(calls, list) and any(
        feedback.KEY in part
        for call in calls
        if isinstance(call, dict)
        for part in (call, call.get("result"))
        if isinstance(part, dict)
    )


def marked(data):
    """Look at both aliases, including conflicting histories, and detect misplaced client fields."""
    return (
        MODE in data
        or COUNT in data
        or _leaked(data)
        or any(
            feedback.marked(msg)
            for key in ("messages", "conversation_history")
            if isinstance(messages := data.get(key), list)
            for msg in messages
        )
    )


def evidence(data, messages):
    """Restore each visible message at its own arrival, without looking at the archive or a later turn."""
    enabled = (
        data.get(MODE) == feedback.MODE and data.get("prompt_version") == "v4" and not _OTHER.intersection(data)
    )
    pending, seen = {}, set()
    output = list(messages)
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            calls = msg.get("tool_calls")
            for request in calls if isinstance(calls, list) else ():
                if isinstance(request, dict) and isinstance(cid := request.get("id"), str) and cid.strip():
                    pending[cid] = None if cid in seen else request
                    seen.add(cid)
        elif msg.get("role") == "tool":
            cid = msg.get("tool_call_id")
            request = pending.pop(cid, None) if isinstance(cid, str) else None
            try:
                _require(enabled and request is not None)
                output[i], _ = feedback.visible(request, msg)
            except ValueError:
                # Preserve location even if the whole receipt will subsequently be rejected.
                output[i] = {**msg, "content": tool_evidence._META}
    return output


def _empty_kind(request, reply, call):
    """A syntax error may reach resource resolution with {}. It cannot establish a query or a target."""
    fn, result = request["function"], call["result"]
    name, args = fn["name"], fn["arguments"]
    if (
        not isinstance(args, str)
        or result.get("params") != {}
        or not reply["content"].startswith(tool_evidence._META)
    ):
        return False
    try:
        json.loads(args)
    except json.JSONDecodeError:
        pass
    else:
        return False
    if (
        any(
            e.get("images") not in (None, [])
            or e.get("tool_name", name) != name
            or e.get("tool_call_id", request["id"]) != request["id"]
            for e in (call, result, reply)
        )
        or call.get("name", name) != name
        or call.get("role", "tool") != "tool"
        or any(e.get("data") not in (None, "") for e in (call, reply))
        or tool_evidence.result_problem(call, {}, message=reply)
    ):
        return False
    issue, body = tool_evidence.unpack(reply["content"], {}, request["id"], name)
    kind, data = query_review.TOOLS[name], query_review._object(body)
    return (
        not issue
        and isinstance(result.get("data"), str)
        and body == result["data"].replace("\r\n", "\n")
        and query_review._classify(kind, None, data) == "kind"
        and (data["total_items_processed"] == 0 if kind == "jq" else data["header"] is None)
    )


def _verified_count(data):
    _require(
        not _leaked(data)
        and not any(policy.marked(data) for policy in (cart_experiment, endpoint_experiment, log_arguments))
    )
    calls, history = data.get("tool_calls", []), holmes_io.history(data)
    _require(isinstance(calls, list) and history and not holmes_io.terminal_problem(data, data.get("result")))
    tool_coach._arrivals(history)
    turns = sum(m.get("role") == "assistant" for m in history)
    for key, value in (("num_compactions", 0), ("num_llm_calls", turns)):
        _require(key not in data or (holmes_io.valid_counter(data[key]) and data[key] == value))
    if not calls:
        _require(not any(m.get("tool_calls") or m.get("role") == "tool" for m in history))
        return 0
    _require(trajectory.observation_events(data))
    requests = {r["id"]: r for m in history if m["role"] == "assistant" for r in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in history if m["role"] == "tool"}
    count = 0
    for call in calls:
        cid, name, result = call["tool_call_id"], call["tool_name"], call["result"]
        request = requests[cid]
        clean, tagged = feedback.visible(request, replies[cid])
        if name in (*query_review.TOOLS, feedback._LOG):
            _require(
                all(
                    e.get("images") in (None, []) and e.get("data") in (None, "")
                    for e in (request, request["function"])
                )
            )
        if name in query_review.TOOLS and result["status"] == "success":
            _require(clean.get("name") == name)
            _require(feedback.bound(request, clean, call) or (not tagged and _empty_kind(request, clean, call)))
        elif (
            name == feedback._LOG
            and result.get("error") == log_arguments._MISSING
            and log_arguments.diagnose(request["function"].get("arguments"))
        ):
            _require(tagged and feedback.bound(request, clean, call))
        else:
            _require(not tagged)
        count += int(tagged)
    return count


def check(data, mode):
    if mode is None:
        return ("unexpected_coach_feedback_mode" if marked(data) else None), None
    if mode != feedback.MODE or data.get(MODE) != mode or COUNT in data or _OTHER.intersection(data):
        return "unexpected_coach_feedback_mode", None
    if data.get("prompt_version") != "v4":
        return "unexpected_prompt_version", None
    try:
        return None, _verified_count(data)
    except feedback._INVALID:
        return "invalid_coach_feedback", None


def check_index(row, mode):
    if mode is None:
        valid = not marked(row)
    elif row.get(MODE) != feedback.MODE or mode != feedback.MODE or _OTHER.intersection(row) or _leaked(row):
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
        raise SystemExit("batch parameters changed or inconsistent coach feedback. Choose a new tag")
