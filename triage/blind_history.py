"""Minimal direct observations for independent tool annotation, without findings or report text."""

from __future__ import annotations

from triage import holmes_io, tool_evidence

_QUERIES = {"kubernetes_jq_query": ("matches_found", "results"), "kubernetes_tabular_query": ("count", "rows")}
_TOOLS = frozenset(
    (*_QUERIES, "kubernetes_count", "fetch_pod_logs", "boutique_pod_metrics", "TodoWrite", "fetch_skill")
)


def _require(ok):
    if not ok:
        raise ValueError("incomplete tool chronology")


def _arguments(value):
    try:
        if isinstance(value, str):
            value = holmes_io.parse_json(value)
        elif value is None:
            return "unreadable", None
        if not holmes_io._same_json(value, value):
            return "unreadable", None
        return ("object", value) if isinstance(value, dict) else ("non_object", None)
    except (ValueError, RecursionError):
        return "unreadable", None


def _counts(call, reply, params, mode):
    """Show no stderr text or interpreted error class. Require a faithful visible copy."""
    name, result = call["tool_name"], call["result"]
    if (
        name not in _QUERIES
        or params is None
        or reply.get("name") != name
        or result.get("status") != "success"
        or not isinstance(result.get("params"), dict)
        or not isinstance(result.get("data"), str)
        or not isinstance(reply.get("content"), str)
        or any(part.get("images") not in (None, []) for part in (reply, call, result))
        or tool_evidence.result_problem(call, params, message=reply)
    ):
        return {}
    issue, body = tool_evidence.unpack(
        reply["content"], params, reply["tool_call_id"], name, require_echo=True, replay_mode=mode
    )
    if issue or body != result["data"].replace("\r\n", "\n"):
        return {}
    try:
        data = holmes_io.parse_object(body)
    except (ValueError, RecursionError):
        return {}
    count_key, rows_key = _QUERIES[name]
    n, rows = data.get(count_key), data.get(rows_key)
    if type(n) is not int or not 0 <= n <= 1_000_000 or not isinstance(rows, list) or len(rows) != n:
        return {}
    if "stderr" not in data or (data["stderr"] is not None and not isinstance(data["stderr"], str)):
        return {}
    return {"count": n, "stderr": bool((data["stderr"] or "").strip())}


def _name(value):
    _require(isinstance(value, str) and value.strip())
    return value


def _project(raw):
    _require(isinstance(raw, dict) and not raw.get("record_only"))
    messages = holmes_io.evidence_history(raw)
    text = raw.get("result", raw.get("analysis"))
    _require(messages and not holmes_io.terminal_problem(raw, text, chat="result" not in raw))
    calls = raw.get("tool_calls", [])
    _require(isinstance(calls, list))
    slots, pending = {}, {}
    for number, call in enumerate(calls, 1):
        cid = _name(call["tool_call_id"])
        _require(cid not in slots and isinstance(call.get("result"), dict))
        slots[cid] = number
    turn, events = 0, [None] * len(calls)
    for message in messages:
        role = message["role"]
        if role == "assistant":
            turn += 1
            batch = message.get("tool_calls")
            if batch is None:
                continue
            _require(isinstance(batch, list))
            for request in batch:
                cid = _name(request["id"])
                number = slots.pop(cid)
                fn = request["function"]
                name = _name(fn["name"])
                _require(name == calls[number - 1]["tool_name"])
                pending[cid] = (number, turn, name, _arguments(fn.get("arguments")))
        elif role == "tool":
            cid = _name(message["tool_call_id"])
            number, issued, name, (syntax, params) = pending.pop(cid)
            _require(message.get("name") in (None, name))
            call = calls[number - 1]
            status = call["result"].get("status")
            events[number - 1] = {
                "call": number,
                "turn": issued,
                "visible_from": turn + 1,
                "tool": name if name in _TOOLS else "unknown",
                "arguments": syntax,
                "status": status if status in ("success", "error", "no_data") else "unknown",
                **_counts(call, message, params, raw.get("endpoint_feedback_mode")),
            }
        else:
            _require(role in ("user", "system", "developer") and not message.get("tool_calls"))
    _require(not slots and not pending and turn > 0)
    for key, expected in (("num_compactions", 0), ("num_llm_calls", turn)):
        _require(key not in raw or (type(raw[key]) is int and raw[key] == expected))
    return {"turns": turn, "events": events}


def project(raw):
    """Use the archive only to number requests and show its recorded outer status."""
    try:
        return _project(raw)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        return None
