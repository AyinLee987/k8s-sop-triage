"""One optional Holmes serialization hint per verified EndpointSlice reply. No retry or request edits."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from functools import wraps

from triage import endpoint_query, holmes_io, query_review, tool_evidence

MODE = "endpoint-slice-fields-v1"
TOOL = "kubernetes_jq_query"
KEY = "endpoint_query_hint"

# Keep the stored hint independent of identifiers, result strings, user labels and future attempts.
ADDRESS = "EndpointSlice addresses are strings. Read .addresses[] without .ip."
PORTS = "Read .ports on the containing EndpointSlice before iterating over .endpoints[]."
VISIBLE = "The containing slice already lists port numbers. Check its .ports before querying again."
READY = "The ready list contains unfiltered addresses. Check each endpoint's .conditions.ready."


def advice(params, saved):
    """Same function for result rendering and offline validation. Never trust incoming hints."""
    if (
        not query_review._valid_query("jq", params)
        or params["kind"].lower() != "endpointslices"
        or not isinstance(saved, str)
        or len(saved) > 131072
    ):
        return None
    data = query_review._object(saved)
    category = query_review._classify("jq", params, data)
    if (
        category not in ("nonempty", "jq_index", "jq_iterate")
        or data["scope"]["api_version"] != "discovery.k8s.io/v1"
    ):
        return None
    try:
        issue = endpoint_query._check(endpoint_query._projection(params["jq_expr"]), data, category)
    except ValueError:
        return None
    if not issue:
        return None
    if issue["issue"] == "address_index":
        return ADDRESS + (" " + PORTS if issue["also_reads_nested_ports"] else "")
    if issue["issue"] in ("port_iteration", "port_missing"):
        hint = VISIBLE if issue.get("slices_with_ports") else PORTS
        return hint + (" " + READY if issue.get("addresses_named_ready") else "")
    return READY if issue["issue"] == "ready_label" else None


def _eligible(call):
    result = call.result
    code = result.return_code
    return (
        call.tool_name == TOOL
        and result.status.value == "success"
        and not holmes_io.reported_error(result.error)
        and (code is None or (type(code) is int and code == 0))
        and not result.images
    )


def _fingerprint(message, cid):
    if (
        isinstance(message, dict)
        and message.get("tool_call_id") == cid
        and message.get("name") == TOOL
        and message.get("role") == "tool"
        and tool_evidence.status_ok(message, "success")
        and isinstance(text := message.get("content"), str)
    ):
        try:
            return hashlib.sha256(text.encode("utf8")).digest()
        except UnicodeEncodeError:
            return None
    return None


def _parts(text):
    """Keep the exact echo and body, allowing only JSON formatting differences inside metadata."""
    echo, _, rest = text.partition("\n" + tool_evidence._META)
    _, end = json.JSONDecoder().raw_decode(rest)
    return echo, holmes_io.parse_object(rest[:end]), rest[end:]


def _only_hint(original, tagged, cid, hint):
    if not _fingerprint(tagged, cid):
        return False
    if not holmes_io._same_json(original, {**tagged, "content": original["content"]}):
        return False
    echo, meta, body = _parts(original["content"])
    tagged_echo, tagged_meta, tagged_body = _parts(tagged["content"])
    return (
        KEY not in meta
        and tagged_echo == echo
        and tagged_body == body
        and holmes_io._same_json(tagged_meta, {**meta, KEY: hint})
    )


def _prepare(call, arguments):
    params = query_review._object(arguments)
    if not params or not tool_evidence.parameters_match(TOOL, params, call.result.params):
        return None
    saved = call.to_client_dict()["result"]["data"]
    hint = advice(params, saved)
    if not hint:
        return None
    cid = call.tool_call_id
    message = call.to_llm_message()
    stamp = _fingerprint(message, cid)
    if not stamp:
        return None
    issue, visible = tool_evidence.unpack(message["content"], params, cid, TOOL, require_echo=True)
    if issue or visible != saved.replace("\r\n", "\n"):
        return None
    return hint, stamp


def adapt(invoke, result_type):
    """Keep the original dispatch, result and client serialization. Bind no global request state."""

    class WithHint(result_type):
        _hint: str = ""
        _stamp: bytes = b""

        def to_llm_message(self, extra_metadata=None, supports_vision=True):
            cid, hint = self.tool_call_id, self._hint
            original = super().to_llm_message(extra_metadata=extra_metadata, supports_vision=supports_vision)
            if (
                extra_metadata
                or not hint
                or not _eligible(self)
                or _fingerprint(original, cid) != self._stamp
            ):
                return original
            # A serializer may reuse its message dictionary. Keep a clean fallback before asking again.
            try:
                original = deepcopy(original)
                tagged = super().to_llm_message(
                    extra_metadata={KEY: hint}, supports_vision=supports_vision
                )
                if (
                    self.tool_call_id == cid
                    and _eligible(self)
                    and _only_hint(original, tagged, cid, hint)
                ):
                    return tagged
            except (ValueError, TypeError, RecursionError):
                return original
            return original

    @wraps(invoke)
    def run(self, tool_to_call, *args, **kwargs):
        call = invoke(self, tool_to_call, *args, **kwargs)
        fn = getattr(tool_to_call, "function", None)
        if (
            type(call) is not result_type
            or getattr(fn, "name", None) != TOOL
            or not isinstance(call.tool_call_id, str)
            or not call.tool_call_id.strip()
            or getattr(tool_to_call, "id", None) != call.tool_call_id
            or not _eligible(call)
        ):
            return call
        try:
            prepared = _prepare(call, getattr(fn, "arguments", None))
        except (ValueError, TypeError, RecursionError):
            return call
        if not prepared:
            return call
        clone = WithHint.model_construct(
            _fields_set=call.model_fields_set, **{key: getattr(call, key) for key in result_type.model_fields}
        )
        clone._hint, clone._stamp = prepared
        return clone

    run._endpoint_feedback_mode = MODE
    return run


def install(dispatcher, result_type):
    """Install once in a checked, isolated process. Keep feedback experiments separate."""
    original = dispatcher._invoke_llm_tool_call
    if (
        hasattr(original, "_log_feedback_mode")
        or hasattr(original, "_endpoint_feedback_mode")
        or original.__globals__.get("ToolCallResult") is not result_type
    ):
        raise ValueError("unexpected dispatcher binding")
    dispatcher._invoke_llm_tool_call = adapt(original, result_type)


def sample():
    """Small synthetic query and response to check a local serializer without calling a tool."""
    scope = {"namespace": "example", "field_selector": None, "label_selector": None}
    params = {
        "kind": "endpointslices",
        **scope,
        "jq_expr": ".items[] | {addresses: [.endpoints[]?.addresses[]?.ip]}",
    }
    data = {
        "scope": {**scope, "resource": params["kind"], "api_version": "discovery.k8s.io/v1"},
        "notes": [],
        "matches_found": 0,
        "total_items_processed": 0,
        "results": [],
        "stderr": 'jq expression failed: jq: error (at <stdin>:1): Cannot index string with string "ip"',
    }
    return params, data


def check_loaded(result_type, structured_type):
    from types import SimpleNamespace

    params, data = sample()
    request = SimpleNamespace(
        id="local-test", function=SimpleNamespace(name=TOOL, arguments=json.dumps(params))
    )
    result = structured_type(status="success", params=params, data=data, return_code=0)
    call = result_type(tool_name=TOOL, tool_call_id=request.id, result=result, description="")
    original = call.to_llm_message()
    client = call.to_client_dict()
    tagged = adapt(lambda *_: call, result_type)(None, request, [])
    message = tagged.to_llm_message()
    problem, visible = tool_evidence.unpack(message["content"], params, request.id, TOOL, endpoint_hint=ADDRESS)
    if (
        problem
        or visible != client["result"]["data"]
        or tagged.to_client_dict() != client
        or tagged.to_llm_message(extra_metadata={"reserved": True}) != call.to_llm_message({"reserved": True})
        or message != call.to_llm_message(extra_metadata={KEY: ADDRESS})
        or original == message
        or call.to_llm_message() != original
    ):
        raise ValueError("unexpected EndpointSlice message format")
