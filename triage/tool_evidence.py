"""Link a Holmes reply to the actual query before citing it. Never expose raw labels."""

from __future__ import annotations

import json

from triage.holmes_io import _same_json, parse_object, reported_error

_ECHO = "Params used for the tool call: "
_END = ". The tool call output follows on the next line.\n"
_META = "tool_call_metadata="
# Optional nulls dropped in the rendered arguments of the recorded Kubernetes tools.
_DROPPED_NULLS = {
    "kubernetes_tabular_query": ("field_selector", "filter_pattern", "label_selector"),
    "kubernetes_jq_query": ("field_selector", "label_selector", "namespace"),
    "kubernetes_count": ("field_selector", "label_selector"),
}


def parameters_match(name, sent, saved):
    if not isinstance(sent, dict) or not isinstance(saved, dict):
        return False
    # The recorded fetch_pod_logs serializer can fill an omitted exclude_filter with null.
    if name == "fetch_pod_logs" and "exclude_filter" not in sent and saved.get("exclude_filter") is None:
        saved = {k: v for k, v in saved.items() if k != "exclude_filter"}
    if omitted := _DROPPED_NULLS.get(name):
        sent = {k: v for k, v in sent.items() if k not in omitted or k in saved or v is not None}
    try:
        return _same_json(sent, saved)
    except (UnicodeEncodeError, RecursionError):
        return False


def status_ok(entry, expected):
    """An omitted outer status is allowed. An explicit one must agree with the evidence used."""
    code = entry.get("return_code")
    return (
        expected in ("success", "no_data")
        and entry.get("status", expected) == expected
        and not reported_error(entry.get("error"))
        and (code is None or (type(code) is int and code == 0))
    )


def agrees_with_error(entry, expected):
    """Check optional failure metadata against a specific, independently verified tool error."""
    code = entry.get("return_code")
    error = entry.get("error")
    return (
        bool(expected)
        and entry.get("status", "error") == "error"
        and (not reported_error(error) or error == expected)
        and (code is None or (type(code) is int and code == 0))
    )


def result_problem(tool, params, *, message=None):
    """Only used with success/no_data candidates. A legitimate failed query stays in the trace."""
    result = tool.get("result")
    if not isinstance(result, dict):
        return "status"
    expected = result.get("status")
    if not status_ok(result, expected) or not status_ok(tool, expected):
        return "status"
    if message is not None and not status_ok(message, expected):
        return "status"
    if "params" in result and not parameters_match(tool.get("tool_name"), params, result["params"]):
        return "saved_parameters"
    return None


def unpack(
    text, params, cid, name, *, require_echo=False, endpoint_hint=None, replay_mode=None, exact_echo=False
):
    """Read only the initial header. With exact_echo, skip serializer exceptions when comparing."""
    if not isinstance(text, str):
        return "header", None
    text = text.replace("\r\n", "\n")
    try:
        annotated = (
            replay_mode is not None
            and name == "kubernetes_jq_query"
            and isinstance(params, dict)
            and isinstance(params.get("kind"), str)
            and params["kind"].lower() == "endpointslices"
        )
        if text.startswith(_ECHO):
            _, stop = json.JSONDecoder().raw_decode(text, len(_ECHO))
            echoed = parse_object(text[len(_ECHO) : stop])
            if not text.startswith(_END + _META, stop):
                return "header", None
            matches = _same_json(params, echoed) if exact_echo else parameters_match(name, params, echoed)
            if not matches:
                return "echo_parameters", None
            text = text[stop + len(_END) :]
        elif require_echo or endpoint_hint is not None or annotated:
            return "header", None
        elif not text.startswith(_META):
            # A bare legacy body is allowed. A malformed wrapper is not a legacy body.
            if text.lstrip().startswith(("Params used for the tool call", "tool_call_metadata")):
                return "header", None
            return None, text
        _, stop = json.JSONDecoder().raw_decode(text, len(_META))
        meta = parse_object(text[len(_META) : stop])
        if meta.get("tool_call_id") != cid:
            return "return_id", None
        if meta.get("tool_name") != name:
            return "return_tool", None
        if annotated:
            # This branch has only the model-visible message. Recompute any
            # expected annotation without reading the tool archive or a later turn.
            from triage import endpoint_feedback

            if endpoint_hint is not None or replay_mode != endpoint_feedback.MODE:
                return "header", None
            endpoint_hint = endpoint_feedback.advice(params, text[stop:])
        if endpoint_hint is not None and (
            name != "kubernetes_jq_query"
            or not isinstance(endpoint_hint, str)
            or not endpoint_hint
            or meta.pop("endpoint_query_hint", None) != endpoint_hint
        ):
            return "header", None
        if meta.keys() != {"tool_name", "tool_call_id"}:
            return "header", None
        body = text[stop:]
        if body.lstrip().startswith((_META, _ECHO)):
            return "header", None
        return None, body
    except (RecursionError, ValueError):
        return "header", None


def envelope(text, payload, params, cid, tool_name):
    issue, body = unpack(text, params, cid, tool_name)
    return not issue and body.strip() == payload.replace("\r\n", "\n")


def problem(tool, params, message, payload, *, compare_archive=False):
    """Explain a source conflict in a structurally linked call, keeping chronology independent."""
    if issue := result_problem(tool, params, message=message):
        return issue
    issue, body = unpack(message.get("content"), params, tool["tool_call_id"], tool["tool_name"])
    if issue:
        return issue
    if body.strip() != payload.replace("\r\n", "\n"):
        return "visible_body"
    if compare_archive and "data" in tool["result"]:
        saved = tool["result"]["data"]
        if not isinstance(saved, str) or saved.replace("\r\n", "\n").strip() != body.strip():
            return "saved_body"
    return None


def _parts(text):
    """Keep the exact echo and body, allowing only JSON formatting differences inside metadata."""
    echo, _, rest = text.partition("\n" + _META)
    _, end = json.JSONDecoder().raw_decode(rest)
    return echo, parse_object(rest[:end]), rest[end:]


def only_hint(original, tagged, key, hint):
    """Compare two already bound tool messages. Never use this to authorize an input field."""
    if not _same_json(original, {**tagged, "content": original["content"]}):
        return False
    echo, meta, body = _parts(original["content"])
    tagged_echo, tagged_meta, tagged_body = _parts(tagged["content"])
    return (
        key not in meta
        and tagged_echo == echo
        and tagged_body == body
        and _same_json(tagged_meta, {**meta, key: hint})
    )


def metadata_field(text, key):
    """Detect an experimental marker in the header, never in parameters or response rows."""
    if not isinstance(text, str):
        return False
    try:
        text = text.replace("\r\n", "\n")
        decoder = json.JSONDecoder()
        if text.startswith(_ECHO):
            _, end = decoder.raw_decode(text, len(_ECHO))
            if not text.startswith(_END, end):
                return False
            text = text[end + len(_END) :]
        if not text.startswith(_META):
            return False
        meta, _ = decoder.raw_decode(text, len(_META))
        return isinstance(meta, dict) and key in meta
    except (RecursionError, ValueError):
        return False
