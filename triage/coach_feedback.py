"""Reversible, call-local hints for the pinned Holmes serializer. Never dispatch a request here."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from functools import partial, wraps

from triage import (
    holmes_io,
    log_arguments,
    query_arguments,
    query_review,
    tool_coach,
    tool_evidence,
    turn_replay,
)

KEY = "tool_coach_hint"
MODE = "tool-errors-v1"
ARGUMENT_MODE = "tool-errors-v2"
MODES = (MODE, ARGUMENT_MODE)
USES_POD_LOGS = True
_LOG = "fetch_pod_logs"
_INVALID = (KeyError, TypeError, AttributeError, ValueError, RecursionError, IndexError, OverflowError)
# Read-only compatibility with the exact v1/v2 annotation on old receipts.
_OLD_LABEL = r"Keep the full service label key. Escape the dot in kubernetes\.io/service-name."
_FIXED = {
    "service_columns": "Read Service ports via .spec.ports[*].port and app via .spec.selector.app. Keep both columns.",
    "service_label": (
        "The tabular tool does not support this label key. If needed and available, use kubernetes_jq_query "
        "for kubernetes.io/service-name in the same scope. Recheck any row filter and match by slice name."
    ),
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


def _checked_pair(request, reply):
    """Apply the same optional-identity rules to a live reply and a restored one."""
    try:
        name = request["function"]["name"]
        return name not in (_LOG, *query_review.TOOLS) or query_arguments._unambiguous(request, reply)
    except _INVALID:
        return False


def hint(request, reply, *, mode=MODE):
    """Allow only a checked error and fixed vocabulary. No report, grade, or other call is an input."""
    _require(mode in MODES)
    if (
        not isinstance(reply, dict)
        or reply.get("role") != "tool"
        or KEY in reply
        or not isinstance(request, dict)
        or not isinstance(fn := request.get("function"), dict)
        or reply.get("tool_name", fn.get("name")) != fn.get("name")
        or (mode == ARGUMENT_MODE and not _checked_pair(request, reply))
    ):
        return None
    pair = [{"role": "assistant", "tool_calls": [request]}, reply]
    if items := tool_coach.advise(pair, service_evidence=False):
        return _text(items[0].summary)
    if mode == ARGUMENT_MODE and (problem := query_arguments.visible(request, reply)):
        # A single-call serializer cannot see parallel requests or prior successes.
        return (
            "Invalid JSON. Check for an identical request before retrying. "
            f"Double-quote only the {problem.field} value. Keep all other arguments."
        )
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


def _restore(request, reply, mode, *, allow_legacy=True):
    """Parse only the initial metadata, never a look-alike string in the body."""
    cid, name = request["id"], request["function"]["name"]
    _require(reply["tool_call_id"] == cid and reply["role"] == "tool" and KEY not in reply)
    _require(reply.get("tool_name", name) == name and reply.get("name", name) == name)
    if not marked(reply):
        _require(hint(request, reply, mode=mode) is None)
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
    expected = hint(request, clean, mode=mode)
    _require(expected == note or (allow_legacy and expected == _FIXED["service_label"] and note == _OLD_LABEL))
    return clean, True


def visible(request, reply, *, mode=MODE):
    """For an enabled trial, reject omitted, substituted and unexpected hints."""
    try:
        clean, tagged = _restore(request, reply, mode)
        if mode == ARGUMENT_MODE:
            _require(_checked_pair(request, clean))
        return clean, tagged
    except _INVALID:
        raise ValueError("unverified tool coach metadata") from None


def bound(request, reply, client):
    """Veto a hint if the client did not record the exact same tool outcome."""
    try:
        fn = request["function"]
        name = fn["name"]
        result = client["result"]
        if (
            not query_arguments.one_text_channel(client, request, reply)
            or request["id"] != client["tool_call_id"]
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


def supports_hint(request, reply, client, *, mode=MODE):
    """A malformed argument can support a hint but never a successful lookup."""
    _require(mode in MODES)
    if mode == ARGUMENT_MODE:
        try:
            if not _checked_pair(request, reply) or not query_arguments._single_receipt(client):
                return False
        except _INVALID:
            return False
    return bound(request, reply, client) or (
        mode == ARGUMENT_MODE and query_arguments.confirmed(request, reply, client)
    )


def _prepare(request, call, mode):
    """Ask the serializer to render a private copy. Only one metadata field may change."""
    try:
        shadow = deepcopy(call)
        client = deepcopy(shadow.to_client_dict())
        before = deepcopy(shadow.to_llm_message())
        note = hint(request, before, mode=mode)
        if not note or not supports_hint(request, before, client, mode=mode):
            return None
        tagged = deepcopy(shadow.to_llm_message(extra_metadata={KEY: note}))
        restored, changed = _restore(request, tagged, mode, allow_legacy=False)
        if mode == ARGUMENT_MODE:
            _require(_checked_pair(request, restored))
        _require(changed and holmes_io._same_json(before, restored))
        _require(holmes_io._same_json(client, shadow.to_client_dict()))
        _require(holmes_io._same_json(before, shadow.to_llm_message()))
        return before, client, tagged, note
    except _INVALID:
        return None


def trial(request, call, *, mode=MODE):
    _require(mode in MODES)
    if prepared := _prepare(request, call, mode):
        return prepared[2]
    return None


def _request(worker, *, mode=MODE):
    """Snapshot only immutable call identity and the actual wire arguments."""
    try:
        cid, fn = worker.id, worker.function
        if any(getattr(part, key, None) not in (None, "") for part in (worker, fn) for key in ("data", "content")):
            return None
        name, args = fn.name, fn.arguments
        if (
            not isinstance(cid, str)
            or not cid.strip()
            or not isinstance(args, str)
            or getattr(worker, "type", "function") != "function"
            or (name != _LOG and name not in query_review.TOOLS)
        ):
            return None
        if mode == ARGUMENT_MODE:
            if (
                getattr(worker, "arguments", None) is not None
                or getattr(fn, "function", None) is not None
                or getattr(fn, "type", "function") != "function"
            ):
                return None
            for obj in (worker, fn):
                if (
                    getattr(obj, "tool_call_id", cid) != cid
                    or getattr(obj, "tool_name", name) != name
                    or getattr(obj, "name", name) != name
                    or any(hasattr(obj, k) for k in ("params", "result", KEY, "endpoint_query_hint"))
                    or any(getattr(obj, k, None) is not None for k in query_arguments._ALTERNATE_CALLS)
                ):
                    return None
        return {"id": cid, "function": {"name": name, "arguments": args}}
    except Exception:  # noqa: BLE001 - an optional snapshot must not prevent dispatch
        return None


def _stamp(*parts):
    # Keep no second copy of the query, log output or message in model private fields.
    data = json.dumps(parts, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf8")).digest()


def adapt(invoke, result_type, *, mode=MODE):
    """One dispatcher invocation. Hold only the fixed hint and checksums on an isolated result."""

    _require(mode in MODES)

    class WithCoach(result_type):
        _coach_note: str = ""
        _coach_before: bytes = b""
        _coach_after: bytes = b""

        def to_llm_message(self, extra_metadata=None, supports_vision=True):
            original = super().to_llm_message(extra_metadata=extra_metadata, supports_vision=supports_vision)
            if extra_metadata or not self._coach_note:
                return original
            try:
                # Keep a clean fallback even if a later serializer reuses a shared mapping.
                original = deepcopy(original)
                shadow = deepcopy(self)
                note = shadow._coach_note
                client = deepcopy(shadow.to_client_dict())
                if _stamp(original, client, note) != self._coach_before:
                    return original
                tagged = deepcopy(
                    super(WithCoach, shadow).to_llm_message(
                        extra_metadata={KEY: note}, supports_vision=supports_vision
                    )
                )
                if _stamp(tagged, shadow.to_client_dict()) == self._coach_after:
                    return tagged
            except Exception:  # noqa: BLE001 - only the alternate renderer may fail here
                return original
            return original

    @wraps(invoke)
    def run(self, tool_to_call, *args, **kwargs):
        request = _request(tool_to_call, mode=mode)
        # Dispatch exceptions are deliberately outside the annotation fallback.
        call = invoke(self, tool_to_call, *args, **kwargs)
        if request is None or type(call) is not result_type or request != _request(tool_to_call, mode=mode):
            return call
        try:
            name = request["function"]["name"]
            if call.tool_name != name or call.tool_call_id != request["id"]:
                return call
            if name == _LOG and getattr(call.result, "error", None) != log_arguments._MISSING:
                return call
            prepared = _prepare(request, call, mode)
            if not prepared:
                return call
            before, client, tagged, note = prepared
            instance = WithCoach.model_construct(
                _fields_set=set(call.model_fields_set),
                **{k: deepcopy(getattr(call, k)) for k in result_type.model_fields},
            )
            instance._coach_note = note
            instance._coach_before = _stamp(before, client, note)
            instance._coach_after = _stamp(tagged, client)
            if not holmes_io._same_json(instance.to_client_dict(), client):
                return call
            return instance
        except Exception:  # noqa: BLE001 - never retry a completed tool on annotation failure
            return call

    run._coach_feedback_mode = mode
    return run


def install(dispatcher, result_type, *, mode=MODE):
    from triage import feedback_adapter

    _require(mode in MODES)
    feedback_adapter.install(dispatcher, result_type, partial(adapt, mode=mode))


def _samples(*, mode=MODE):
    from triage import endpoint_feedback

    _require(mode in MODES)

    args = (
        '{"namespace":"boutique","pod_name":"frontend-synthetic","limit":10,'
        '"filter":slow,"exclude_filter":null,'
        '"start_time":"2025-01-01T00:00:00Z","end_time":"2025-01-01T00:01:00Z"}'
    )
    yield _LOG, args, {"status": "error", "params": {}, "error": log_arguments._MISSING}
    params, data = endpoint_feedback.sample()
    params["namespace"] = data["scope"]["namespace"] = "boutique"
    yield (
        endpoint_feedback.TOOL,
        json.dumps(params),
        {"status": "success", "params": params, "data": data, "return_code": 0},
    )
    scope = {"namespace": "boutique", "field_selector": None, "label_selector": None}
    params = {
        **scope,
        "kind": "services",
        "filter_pattern": None,
        "columns": "NAME:.metadata.name,PORTS:[.spec.ports[].port],APP:[.spec.selector.app]",
    }
    data = {
        "scope": scope,
        "notes": [],
        "rows": [],
        "count": 0,
        "header": None,
        "stderr": "error: invalid array index .spec.ports[",
    }
    yield (
        "kubernetes_tabular_query",
        json.dumps(params),
        {"status": "success", "params": params, "data": data, "return_code": 0},
    )

    if mode == ARGUMENT_MODE:
        # Invalid JSON reaches this serializer as empty parameters, with no echo.
        scope = dict.fromkeys(("namespace", "field_selector", "label_selector"))
        for name, field, value, projection, data in (
            (
                "kubernetes_tabular_query",
                "filter_pattern",
                "Pending|Failed",
                {"columns": "NAME:.metadata.name,PHASE:.status.phase"},
                {
                    "scope": scope,
                    "count": 0,
                    "header": None,
                    "rows": [],
                    "stderr": 'error: the server doesn\'t have a resource type ""',
                },
            ),
            (
                "kubernetes_jq_query",
                "label_selector",
                "tier=demo",
                {"jq_expr": ".items[].metadata.name"},
                {
                    "scope": None,
                    "total_items_processed": 0,
                    "matches_found": 0,
                    "results": [],
                    "stderr": "Unable to find resource kind",
                },
            ),
        ):
            args = json.dumps({**scope, "kind": "pods", "namespace": "boutique", **projection, field: value})
            yield (
                name,
                args.replace(json.dumps(value), value),
                {"status": "success", "params": {}, "data": {**data, "notes": []}, "return_code": 0},
            )


def check_loaded(result_type, structured_type, *, mode=MODE):
    """Verify all three message formats without initializing any backend or reading a transcript."""
    from types import SimpleNamespace

    for name, args, result in _samples(mode=mode):
        worker = SimpleNamespace(id="local-check", function=SimpleNamespace(name=name, arguments=args))
        call = result_type(
            tool_name=name, tool_call_id=worker.id, result=structured_type(**result), description=""
        )
        before, client = deepcopy(call.to_llm_message()), deepcopy(call.to_client_dict())
        annotated = adapt(lambda *_, saved=call: saved, result_type, mode=mode)(None, worker)
        message = annotated.to_llm_message()
        restored, changed = visible(_request(worker, mode=mode), message, mode=mode)
        _require(changed and restored == before and message == annotated.to_llm_message(supports_vision=False))
        _require(
            annotated.to_client_dict() == client == call.to_client_dict() and call.to_llm_message() == before
        )
        _require(
            annotated.to_llm_message(extra_metadata={"reserved": True})
            == call.to_llm_message({"reserved": True})
        )
