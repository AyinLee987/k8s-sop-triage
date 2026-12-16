"""Share result isolation between optional, mutually exclusive Holmes message hints."""

from __future__ import annotations

import hashlib
from copy import deepcopy
from functools import wraps

from triage import holmes_io, query_review, tool_evidence


def _eligible(call, tool):
    result = call.result
    code = result.return_code
    return (
        call.tool_name == tool
        and result.status.value == "success"
        and not holmes_io.reported_error(result.error)
        and (code is None or (type(code) is int and code == 0))
        and not result.images
    )


def _fingerprint(message, cid, tool, hint):
    if (
        isinstance(message, dict)
        and message.get("tool_call_id") == cid
        and message.get("name") == tool
        and message.get("role") == "tool"
        and tool_evidence.status_ok(message, "success")
        and isinstance(text := message.get("content"), str)
    ):
        try:
            return hashlib.sha256(text.encode("utf8")).digest() + hashlib.sha256(hint.encode("utf8")).digest()
        except UnicodeEncodeError:
            return None
    return None


def _only_hint(original, tagged, cid, hint, tool, key):
    return bool(_fingerprint(tagged, cid, tool, hint) and tool_evidence.only_hint(original, tagged, key, hint))


def _prepare(call, arguments, tool, advice):
    params = query_review._object(arguments)
    if not params or not tool_evidence.parameters_match(tool, params, call.result.params):
        return None
    client = call.to_client_dict()
    if (
        client.get("tool_call_id") != call.tool_call_id
        or client.get("tool_name") != tool
        or tool_evidence.result_problem(client, params)
        or client["result"].get("status") != "success"
        or client["result"].get("images")
        or not isinstance(saved := client["result"].get("data"), str)
    ):
        return None
    hint = advice(params, saved)
    if not hint:
        return None
    cid = call.tool_call_id
    message = call.to_llm_message()
    stamp = _fingerprint(message, cid, tool, hint)
    if not stamp:
        return None
    issue, visible = tool_evidence.unpack(message["content"], params, cid, tool, require_echo=True)
    if issue or visible != saved.replace("\r\n", "\n"):
        return None
    return hint, stamp


def adapt(invoke, result_type, *, tool, key, advice, marker, mode):
    """Keep the original dispatch, result and client serialization. Bind no global request state."""

    class WithHint(result_type):
        _hint: str = ""
        _stamp: bytes = b""

        def to_llm_message(self, extra_metadata=None, supports_vision=True):
            cid, hint = self.tool_call_id, self._hint
            original = super().to_llm_message(extra_metadata=extra_metadata, supports_vision=supports_vision)
            if (
                extra_metadata
                or not isinstance(hint, str)
                or not hint
                or not _eligible(self, tool)
                or _fingerprint(original, cid, tool, hint) != self._stamp
            ):
                return original
            # A serializer may reuse its message dictionary. Keep a clean fallback before asking again.
            try:
                original = deepcopy(original)
                # A second serializer pass must not mutate the tool result the
                # client will receive, even if it returns a valid-looking header.
                shadow = deepcopy(self)
                tagged = super(WithHint, shadow).to_llm_message(
                    extra_metadata={key: hint}, supports_vision=supports_vision
                )
                if (
                    shadow.tool_call_id == cid
                    and _eligible(shadow, tool)
                    and holmes_io._same_json(self.to_client_dict(), shadow.to_client_dict())
                    and _only_hint(original, tagged, cid, hint, tool, key)
                ):
                    return tagged
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                return original
            return original

    @wraps(invoke)
    def run(self, tool_to_call, *args, **kwargs):
        call = invoke(self, tool_to_call, *args, **kwargs)
        fn = getattr(tool_to_call, "function", None)
        if (
            type(call) is not result_type
            or getattr(fn, "name", None) != tool
            or not isinstance(call.tool_call_id, str)
            or not call.tool_call_id.strip()
            or getattr(tool_to_call, "id", None) != call.tool_call_id
            or not _eligible(call, tool)
        ):
            return call
        try:
            prepared = _prepare(call, getattr(fn, "arguments", None), tool, advice)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return call
        if not prepared:
            return call
        clone = WithHint.model_construct(
            _fields_set=call.model_fields_set, **{key: getattr(call, key) for key in result_type.model_fields}
        )
        clone._hint, clone._stamp = prepared
        return clone

    setattr(run, marker, mode)
    return run


def install(dispatcher, result_type, adapter):
    """Install once in a checked, isolated process. Keep feedback experiments separate."""
    original = dispatcher._invoke_llm_tool_call
    if (
        hasattr(original, "_log_feedback_mode")
        or hasattr(original, "_endpoint_feedback_mode")
        or hasattr(original, "_cart_feedback_mode")
        or hasattr(original, "_coach_feedback_mode")
        or original.__globals__.get("ToolCallResult") is not result_type
    ):
        raise ValueError("unexpected dispatcher binding")
    dispatcher._invoke_llm_tool_call = adapter(original, result_type)
