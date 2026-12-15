"""Offline fetch_pod_logs argument replay. Only the synthetic backend counts calls.

The pinned dispatcher, safeguards, tool schema, coercion, parameter validation and
message formatting are real. No Holmes import, model, kubectl or live log access.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
import time
import typing
from contextlib import nullcontext
from enum import Enum
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from triage.log_arguments import diagnose
from triage.log_precision import HASHES as LOG_HASHES
from triage.log_precision import SHA, installed_root

HASHES = {
    "core/json_schema_coerce.py": "463304b4617dcce83867e890afb8af40b20e43453f2cbbd0198cf369fc94c2b2",
    "core/tools.py": "83c2c232a53bd832197a732620957e51abdd91f0bb08eae3e3f3a30869b2d13e",
    "core/models.py": "46a223f2982a2dd59072d505eaed6cf5a4000d4aa7afb18b2da8a3753e3ef20b",
    "core/safeguards.py": "de018e6693a56ca94da9d094b1845fc790b1ef1dce5f58bab4092e576fe8873b",
    "plugins/toolsets/utils.py": LOG_HASHES["utils.py"],
    "plugins/toolsets/logging_utils/logging_api.py": LOG_HASHES["logging_utils/logging_api.py"],
    "core/tool_calling_llm.py": "bdd4ac4b5cdb36cc443ad4d66160fadf9b8530df3c586d737dc37295acf18a79",
}


def _verified(source):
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


def _ignore(*args, **kwargs):
    pass


def load(source):
    """Verify every byte before compiling any definitions. All logging sinks discard their inputs."""
    files = _verified(source)
    from pydantic import BaseModel, Field, field_validator

    counts = SimpleNamespace(warnings=0, backend_calls=0, errors=0)

    def warning(*args, **kwargs):
        counts.warnings += 1

    def error(*args, **kwargs):
        counts.errors += 1

    sink = SimpleNamespace(warning=warning, error=error, info=_ignore, debug=_ignore)
    env = {
        "__name__": "pinned_holmes_arguments",
        **{k: getattr(typing, k) for k in ("Any", "Dict", "List", "Tuple", "Optional")},
        "json": json,
        "time": time,
        "Enum": Enum,
        "BaseModel": BaseModel,
        "Field": Field,
        "field_validator": field_validator,
        "logging": sink,
        "logger": sink,
        "display_logger": sink,
        "ToolInvokeContext": SimpleNamespace,
        "ChatCompletionMessageToolCall": SimpleNamespace,
        "TracingFactory": SimpleNamespace(get_metrics=_ignore),
        "ToolCallingLLM": SimpleNamespace(_log_tool_call_result=_ignore),
        "TOOL_CALL_SAFEGUARDS_ENABLED": True,
        "_LOCAL_BASH_PREFIX_SCOPE": "",
        "ToolParameter": dict,
        "truncate_logs": _ignore,
        "spill_oversized_tool_result": _ignore,
    }

    def include(path, *names):
        tree = ast.parse(files[path])
        selected = []
        for name in names:
            node = tree
            for part in name.split("."):
                node = next(n for n in node.body if getattr(n, "name", None) == part)
            selected.append(node)
        if path.endswith("logging_api.py"):
            constants = {
                "DEFAULT_LOG_LIMIT",
                "POD_LOGGING_TOOL_NAME",
                "SECONDS_PER_DAY",
                "DEFAULT_TIME_SPAN_SECONDS",
            }
            selected = [
                n
                for n in tree.body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", None) in constants
            ] + selected
        if path == "core/json_schema_coerce.py":
            selected = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AnnAssign))]
        code = ast.Module(body=selected, type_ignores=[])
        exec(compile(code, path, "exec", dont_inherit=True), env)  # noqa: S102 - digest-checked definitions

    include("core/json_schema_coerce.py")
    include(
        "core/tools.py",
        "StructuredToolResultStatus",
        "StructuredToolResult",
        "Tool.invoke",
        "Tool._coerce_params",
    )
    include("core/models.py", "ToolCallResult", "format_tool_result_data")
    include("core/safeguards.py", "_has_previous_exact_same_tool_call", "prevent_overly_repeated_tool_call")
    include("plugins/toolsets/utils.py", "get_param_or_raise")

    class Tool(SimpleNamespace):
        icon_url = None
        invoke = env["invoke"]
        _coerce_params = env["_coerce_params"]
        _get_approval_requirement = _ignore

        def _apply_transformers(self, result):
            return result

    env["Tool"] = Tool
    include("plugins/toolsets/logging_utils/logging_api.py", "FetchPodLogsParams", "PodLoggingTool")
    include(
        "core/tool_calling_llm.py",
        "_bash_prefix_scope",
        "ToolCallingLLM._directly_invoke_tool_call",
        "ToolCallingLLM._invoke_llm_tool_call",
    )

    def fake_fetch(params):
        counts.backend_calls += 1
        return env["StructuredToolResult"](status="success", params=params.model_dump())

    tool = env["PodLoggingTool"](SimpleNamespace(name="local", fetch_pod_logs=fake_fetch))

    class Dispatcher:
        llm = SimpleNamespace(get_max_token_count_for_single_tool=lambda: 100)
        tool_results_dir = None
        tool_executor = SimpleNamespace(
            ensure_toolset_initialized=_ignore,
            get_tool_by_name=lambda *a, **k: tool,
            get_toolset_name=_ignore,
        )
        _directly_invoke_tool_call = env["_directly_invoke_tool_call"]
        invoke = env["_invoke_llm_tool_call"]

    return SimpleNamespace(
        invoke=Dispatcher().invoke,
        guard=env["prevent_overly_repeated_tool_call"],
        counts=counts,
        lock=Lock(),
    )


def _step(api, raw, stage, previous, expected=None):
    api.counts.warnings = api.counts.backend_calls = 0
    request = SimpleNamespace(id=stage, function=SimpleNamespace(name="fetch_pod_logs", arguments=raw))
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=_ignore)))
    call = api.invoke(request, previous, trace_span=span)
    message = call.to_llm_message()
    result = call.result
    if result.error == 'Tool call failed: Missing param "namespace"':
        status = "missing_namespace"
    elif result.error and result.error.startswith("Refusing to run this tool call"):
        status = "repeat_blocked"
    elif result.status.value == "success" and not result.error:
        status = "reached_backend"
    else:
        raise ValueError("unexpected tool outcome")
    if (
        message["tool_call_id"] != request.id
        or result.params != (expected or {})
        or (result.error and result.error not in message["content"])
    ):
        raise ValueError("unexpected tool result")
    # Only the first, failed invocation enters the history. Both branches see the same prefix.
    if stage == "before":
        previous.append(call.to_client_dict())
    return {
        "status": status,
        "params": len(result.params),
        "warnings": api.counts.warnings,
        "backend_calls": api.counts.backend_calls,
    }


def replay(api, raw: str) -> dict | None:
    """In-memory comparison. Return only controlled categories and counts. Never infer a missing value."""
    try:
        problem = diagnose(raw)
        if problem is None and not (
            isinstance(raw, str)
            and len(raw) <= 4096
            and re.fullmatch(r"[ \n\r\t]*\{[ \n\r\t]*\}[ \n\r\t]*", raw)
        ):
            return None
        quoted = problem.quoted if problem else None
        history = []
        with api.lock:
            before = _step(api, raw, "before", history)
            repeated = _step(api, raw, "repeated", history)
            after = _step(api, quoted, "after", history, problem.params) if quoted else None
        return {
            "defect": "empty_object" if not problem else ("unquoted" if quoted else "missing_value"),
            "field": problem.key if problem else None,
            "before": before,
            "repeated": repeated,
            "after": after,
        }
    except Exception:  # noqa: BLE001 - upstream exceptions may contain raw arguments
        raise ValueError("argument comparison failed") from None


def _cases():
    params = {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "limit": 12,
        "filter": "added|cleared",
        "exclude_filter": "health",
        "start_time": "2025-01-01T00:00:00Z",
        "end_time": "2025-01-01T00:01:00Z",
    }
    text = json.dumps(params)
    for key in ("filter", "exclude_filter", "start_time", "end_time"):
        yield "unquoted", key, text.replace(json.dumps(params[key]), params[key])
        if key in ("filter", "exclude_filter"):
            yield "missing_value", key, text.replace(json.dumps(params[key]), "")
    yield "empty_object", None, "{}"


def learning(api, source):
    """Replay only the matched argument text. Do not load labels, send requests or output free text."""
    from scripts.trajectory_cost import sources
    from triage.holmes_io import read_response
    from triage.log_arguments import inspect
    from triage.trajectory import review

    files = sources(source)
    rows = []
    queries = invalid = 0
    for path in files:
        record = read_response(path)
        trace = review(record)
        if any(f["code"] in ("incomplete_trace", "run_error") for f in trace["findings"]):
            raise ValueError("failed or unlinked investigation")
        queries += sum(event["tool"] == "fetch_pod_logs" for event in trace["events"])
        invalid += sum(bool(event.get("invalid_arguments")) for event in trace["events"])
        view = inspect(record, trace)
        if not view:
            continue
        messages = record.get("messages") or record["conversation_history"]
        by_id = {
            req["id"]: req["function"].get("arguments")
            for msg in messages
            if isinstance(msg, dict) and msg.get("role") == "assistant"
            for req in msg.get("tool_calls") or []
            if req.get("function", {}).get("name") == "fetch_pod_logs"
        }
        for row in view["rows"]:
            call = record["tool_calls"][row["call"] - 1]
            case = replay(api, by_id[call["tool_call_id"]])
            if not case or any(case[k] != row[k] for k in ("field", "defect")):
                raise ValueError("inconsistent request diagnosis")
            rows.append(
                {
                    "source": path.stem,
                    "call": row["call"],
                    **case,
                    "same_parameters_later": any(c["exact"] for c in row["comparisons"]),
                }
            )
    return {"runs": len(files), "log_calls": queries, "invalid_arguments": invalid, "replayed": rows}


def reproduce(source, *, learn=None):
    api = load(source)
    cases = []
    for defect, key, raw in _cases():
        case = replay(api, raw)
        expected = {"warnings": int(defect != "empty_object"), "params": 0, "backend_calls": 0}
        after = {"status": "reached_backend", "warnings": 0, "params": 7, "backend_calls": 1}
        if case != {
            "defect": defect,
            "field": key,
            "before": {**expected, "status": "missing_namespace"},
            "repeated": {**expected, "status": "repeat_blocked"},
            "after": after if defect == "unquoted" else None,
        }:
            raise ValueError("unexpected pinned behavior")
        cases.append(case)
    result = {"sha": SHA, "cases": cases}
    if learn is not None:
        result["learning"] = learning(api, learn)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path, help="Local root containing the verified holmes/ source files")
    inputs.add_argument("--installed", action="store_true", help="Use the pinned local installation")
    parser.add_argument("--learn", type=Path, help="Also check one approved FL file or the 24 learning traces")
    args = parser.parse_args(argv)
    try:
        result = reproduce(installed_root() if args.installed else args.source, learn=args.learn)
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        parser.exit(
            2, f"Reproduction incomplete ({type(exc).__name__}). Check source hashes and dependencies.\n"
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
