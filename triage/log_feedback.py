"""Process-local feedback for invalid log arguments. Never modify requests or client results."""

from __future__ import annotations

import hashlib
from functools import wraps
from pathlib import Path

from triage import log_arguments, log_precision, tool_evidence
from triage.log_precision import HASHES as LOG_HASHES

MODE = log_arguments.HINT_MODE

HASHES = {
    "core/json_schema_coerce.py": "463304b4617dcce83867e890afb8af40b20e43453f2cbbd0198cf369fc94c2b2",
    "core/tools.py": "83c2c232a53bd832197a732620957e51abdd91f0bb08eae3e3f3a30869b2d13e",
    "core/models.py": "46a223f2982a2dd59072d505eaed6cf5a4000d4aa7afb18b2da8a3753e3ef20b",
    "core/safeguards.py": "de018e6693a56ca94da9d094b1845fc790b1ef1dce5f58bab4092e576fe8873b",
    "plugins/toolsets/utils.py": LOG_HASHES["utils.py"],
    "plugins/toolsets/logging_utils/logging_api.py": LOG_HASHES["logging_utils/logging_api.py"],
    "core/tool_calling_llm.py": "bdd4ac4b5cdb36cc443ad4d66160fadf9b8530df3c586d737dc37295acf18a79",
}


def verified(source):
    root = Path(source).resolve() / "holmes"
    files = {}
    for name, digest in HASHES.items():
        path = root / name
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 100_000:
            raise ValueError("missing or unsafe pinned source")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("source digest mismatch")
        files[name] = data
    return files


def installed_root():
    root = log_precision.installed_root()
    verified(root)
    return root


def _eligible(call):
    result = call.result
    code = getattr(result, "return_code", None)
    return (
        call.tool_name == "fetch_pod_logs"
        and result.status.value == "error"
        and result.error == log_arguments._MISSING
        and result.params == {}
        and (code is None or (type(code) is int and code == 0))
    )


def _message(message, call, suffix):
    if not suffix or not _eligible(call) or not isinstance(message, dict):
        return message
    content = message.get("content")
    if (
        not tool_evidence.agrees_with_error(message, log_arguments._MISSING)
        or message.get("tool_call_id") != call.tool_call_id
        or message.get("role") != "tool"
        or message.get("name") != call.tool_name
        or not isinstance(content, str)
        or not content.startswith("tool_call_metadata=")
        or not content.endswith(":\n\n")
        or not log_arguments._namespace_reply(content, call.tool_call_id)
    ):
        return message
    return {**message, "content": content + suffix}


def adapt(invoke, result_type):
    """Only customize serialization of the specific failed result. No shared ID map."""

    class WithHint(result_type):
        _hint: str = ""

        def to_llm_message(self, *args, **kwargs):
            return _message(super().to_llm_message(*args, **kwargs), self, self._hint)

    @wraps(invoke)
    def run(self, tool_to_call, *args, **kwargs):
        # The upstream dispatcher retains control of parsing, approvals, repeat checks,
        # execution and telemetry. Never call the tool a second time on any error.
        call = invoke(self, tool_to_call, *args, **kwargs)
        fn = getattr(tool_to_call, "function", None)
        if (
            type(call) is not result_type
            or getattr(fn, "name", None) != "fetch_pod_logs"
            or not call.tool_call_id
            or getattr(tool_to_call, "id", None) != call.tool_call_id
            or not _eligible(call)
        ):
            return call
        problem = log_arguments.diagnose(getattr(fn, "arguments", None))
        if not problem:
            return call
        clone = WithHint.model_construct(
            _fields_set=call.model_fields_set,
            **{key: getattr(call, key) for key in result_type.model_fields},
        )
        clone._hint = log_arguments.hint(problem)
        return clone

    run._log_feedback_mode = MODE
    return run


def install(dispatcher, result_type):
    original = dispatcher._invoke_llm_tool_call
    if (
        hasattr(original, "_log_feedback_mode")
        or hasattr(original, "_endpoint_feedback_mode")
        or original.__globals__.get("ToolCallResult") is not result_type
    ):
        raise ValueError("unexpected dispatcher binding")
    dispatcher._invoke_llm_tool_call = adapt(original, result_type)


def check_loaded(result_type, structured_type):
    """Exercise the loaded result serializer without calling a tool or loading credentials."""
    from types import SimpleNamespace

    raw = (
        '{"namespace":"boutique","pod_name":"frontend-synthetic","limit":10,'
        '"filter":slow,"exclude_filter":null,'
        '"start_time":"2025-01-01T00:00:00Z","end_time":"2025-01-01T00:01:00Z"}'
    )
    name = "fetch_pod_logs"
    req = SimpleNamespace(id="local-check", function=SimpleNamespace(name=name, arguments=raw))
    result = structured_type(status="error", params={}, error=log_arguments._MISSING)
    call = result_type(tool_name=name, tool_call_id=req.id, result=result, description="")
    original = call.to_llm_message()
    tagged = adapt(lambda *_: call, result_type)(None, req, [])
    if (
        tagged.to_client_dict() != call.to_client_dict()
        or tagged.to_llm_message()
        != {**original, "content": original["content"] + log_arguments.hint(log_arguments.diagnose(raw))}
        or call.to_llm_message() != original
    ):
        raise ValueError("unexpected loaded Holmes result behavior")
