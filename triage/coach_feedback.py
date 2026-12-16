"""Reversible, call-local hints for the pinned Holmes serializer. Never dispatch a request here."""

from __future__ import annotations

import json
from copy import deepcopy

from triage import (
    holmes_io,
    log_arguments,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)

KEY = "tool_coach_hint"
MODE = "tool-errors-v1"
_LOG = "fetch_pod_logs"
_INVALID = (KeyError, TypeError, AttributeError, ValueError, RecursionError, IndexError, OverflowError)
_FIXED = {
    "service_columns": "Read Service ports via .spec.ports[*].port and app via .spec.selector.app. Keep both columns.",
    "service_label": r"Keep the full service label key. Escape the dot in kubernetes\.io/service-name.",
    "container_index": "The second container is missing in at least one row. Check images by container name.",
    "columns": "Check the column paths and array sizes before using this table.",
    "selector": "Check label and field selectors separately. The string null is a literal.",
    "jq_syntax": "Check jq syntax before interpreting the result.",
    "jq_index": "Check the value type before indexing it.",
    "jq_iterate": "Check which array was absent or null before iterating.",
}
_ENDPOINT = {
    "drop_ip": "Read address strings directly without .ip.",
    "slice_ports": "For endpoint ports, read ports from the parent slice.",
    "preserve_missing": "Keep missing ports distinct from an empty list.",
}


def _require(ok):
    if not ok:
        raise ValueError("unverified tool coach metadata")


def _text(info):
    code = info["code"]
    if code == "log_missing_value":
        return f"Invalid JSON. Confirm the missing {info['field']} value before retrying."
    if code == "log_unquoted":
        return f"Invalid JSON. Double-quote only the {info['field']} value. Keep all other arguments."
    if code in ("jq_index", "jq_iterate") and info["edits"]:
        notes = [_ENDPOINT[key] for key in info["edits"]]
        if info["review_ready"]:
            notes.append("A ready alias does not filter endpoints.")
        return " ".join(notes)
    return _FIXED[info.get("issue", code)]


def hint(request, reply):
    """Allow only a checked error and fixed vocabulary. No report, grade, or other call is an input."""
    if (
        not isinstance(reply, dict)
        or reply.get("role") != "tool"
        or KEY in reply
        or not isinstance(request, dict)
        or not isinstance(fn := request.get("function"), dict)
        or reply.get("tool_name", fn.get("name")) != fn.get("name")
    ):
        return None
    pair = [{"role": "assistant", "tool_calls": [request]}, reply]
    if items := tool_coach.advise(pair):
        return _text(items[0].summary)
    return None


def marked(reply):
    """Include a damaged leading header. Never scan a successfully parsed header's body."""
    if not isinstance(reply, dict) or reply.get("role") != "tool":
        return False
    if KEY in reply:
        return True
    text = reply.get("content")
    if not isinstance(text, str):
        return False
    text = text.lstrip()
    if text.startswith(tool_evidence._ECHO):
        if tool_evidence.metadata_field(text, KEY):
            return True
        # The pinned echo is a single JSON line. The header starts on the next one.
        text = text.partition("\n")[2].lstrip()
    if not text.startswith(tool_evidence._META):
        return False
    tail = text[len(tool_evidence._META) :].lstrip()
    try:
        meta, _ = json.JSONDecoder().raw_decode(tail)
        return isinstance(meta, dict) and KEY in meta
    except (ValueError, RecursionError):
        return json.dumps(KEY) in tail.partition("\n")[0]


def _restore(request, reply):
    """Parse only the initial metadata, never a look-alike string in the body."""
    cid, name = request["id"], request["function"]["name"]
    _require(reply["tool_call_id"] == cid and reply["role"] == "tool" and KEY not in reply)
    _require(reply.get("tool_name", name) == name and reply.get("name", name) == name)
    if not marked(reply):
        _require(hint(request, reply) is None)
        return reply, False
    text = reply["content"]
    decoder = json.JSONDecoder()
    start = 0
    if text.startswith(tool_evidence._ECHO):
        _, end = decoder.raw_decode(text, len(tool_evidence._ECHO))
        _require(text.startswith(tool_evidence._END, end))
        start = end + len(tool_evidence._END)
    _require(text.startswith(tool_evidence._META, start))
    start += len(tool_evidence._META)
    _, end = decoder.raw_decode(text, start)
    meta = holmes_io.parse_object(text[start:end])
    note = meta.pop(KEY)
    _require(isinstance(note, str) and note and meta == {"tool_name": name, "tool_call_id": cid})
    # The pinned serializer appends these fields in this order, after any extra metadata.
    base = {"tool_name": name, "tool_call_id": cid}
    _require(text[start:end] == json.dumps({KEY: note, **base}))
    clean = {**reply, "content": text[:start] + json.dumps(base) + text[end:]}
    _require(hint(request, clean) == note)
    return clean, True


def visible(request, reply):
    """For an enabled trial, reject omitted, substituted and unexpected hints."""
    try:
        return _restore(request, reply)
    except _INVALID:
        raise ValueError("unverified tool coach metadata") from None


def bound(request, reply, client):
    """Veto a hint if the client did not record the exact same tool outcome."""
    try:
        fn = request["function"]
        name = fn["name"]
        result = client["result"]
        if (
            request["id"] != client["tool_call_id"]
            or request["id"] != reply["tool_call_id"]
            or client["tool_name"] != name
            or client.get("name", name) != name
            or client.get("role", "tool") != "tool"
            or reply.get("tool_name", name) != name
            or result.get("tool_name", name) != name
            or result.get("tool_call_id", request["id"]) != request["id"]
            or any(KEY in e for e in (client, result, reply))
            or reply.get("name", name) != name
            or reply.get("role") != "tool"
            or any(e.get("images") not in (None, []) for e in (client, result, reply))
            or client.get("data") not in (None, "")
            or reply.get("data") not in (None, "")
        ):
            return False
        if name == _LOG:
            return (
                result.get("status") == "error"
                and result.get("error") == log_arguments._MISSING
                and result.get("params") == {}
                and result.get("data") in (None, "")
                and all(
                    tool_evidence.agrees_with_error(e, log_arguments._MISSING) for e in (client, result, reply)
                )
                and reply["content"].startswith(tool_evidence._META)
                and log_arguments._namespace_reply(reply["content"], request["id"])
            )
        params = query_review._object(fn["arguments"])
        if (
            name not in query_review.TOOLS
            or params is None
            or "params" not in result
            or result.get("status") != "success"
            or not isinstance(result.get("data"), str)
            or tool_evidence.result_problem(client, params, message=reply)
        ):
            return False
        state, body = turn_replay.visible_body(params, reply, name)
        return state == "verified" and body == result["data"].replace("\r\n", "\n")
    except _INVALID:
        return False


def trial(request, call):
    """Ask the serializer to render a private copy. Only one metadata field may change."""
    try:
        shadow = deepcopy(call)
        client = deepcopy(shadow.to_client_dict())
        before = deepcopy(shadow.to_llm_message())
        note = hint(request, before)
        if not note or not bound(request, before, client):
            return None
        tagged = deepcopy(shadow.to_llm_message(extra_metadata={KEY: note}))
        restored, changed = visible(request, tagged)
        _require(changed and holmes_io._same_json(before, restored))
        _require(holmes_io._same_json(client, shadow.to_client_dict()))
        _require(holmes_io._same_json(before, shadow.to_llm_message()))
        return tagged
    except _INVALID:
        return None
