"""Offline, sequential fetch_pod_logs retries with the pinned repeat guard enabled.

The in-memory backend returns synthetic no_data on first entry. Retrying
counts entry without fetching logs. The separate serializer collision
uses arbitrary successful text and makes no claim about real log page formats.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro as upstream

TOOL = "fetch_pod_logs"


def _initial(api, sent, expected):
    # _step accepts success and specific failures only. Run the same dispatcher
    # here to seed a real client history with a synthetic no_data response.
    toolset = api.invoke.__self__.tool_executor.get_tool_by_name(TOOL)._toolset
    fetch = toolset.fetch_pod_logs

    def empty(params):
        result = fetch(params)  # counts entry and saves the schema's complete parameter dump
        return api.structured_type(status="no_data", params=result.params)

    api.counts.warnings = api.counts.backend_calls = 0
    request = SimpleNamespace(id="initial", function=SimpleNamespace(name=TOOL, arguments=json.dumps(sent)))
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    with patch.object(toolset, "fetch_pod_logs", empty):
        call = api.invoke(request, [], trace_span=span)
    client = call.to_client_dict()
    if (
        api.counts.backend_calls != 1
        or api.counts.warnings
        or call.result.status.value != "no_data"
        or call.result.error
        or client["tool_name"] != TOOL
        or client["result"]["status"] != "no_data"
        or client["result"]["params"] != expected
    ):
        raise ValueError("unexpected initial log query")
    return client, api.counts.backend_calls


def _retry(api, client, sent, expected, blocked):
    # Keep the actual refusal object for a serializer-only counterexample.
    calls = []

    def capture(*args, **kwargs):
        call = api.invoke(*args, **kwargs)
        calls.append(call)
        return call

    observed = SimpleNamespace(counts=api.counts, invoke=capture)
    step = upstream._step(observed, json.dumps(sent), "retry", [client], expected)
    if (
        len(calls) != 1
        or step["warnings"]
        or api.counts.errors
        or step["backend_calls"] != int(not blocked)
        or step["status"] != ("repeat_blocked" if blocked else "reached_backend")
    ):
        raise ValueError("unexpected log retry")
    return step, calls[0]


def _collision(api, refusal):
    """Hold the call ID and parameters fixed in two alternative outcomes."""
    result = refusal.result
    if result.status.value != "error" or not result.error:
        raise ValueError("expected a refusal")

    def success(data):
        return api.result_type(
            tool_call_id=refusal.tool_call_id,
            tool_name=refusal.tool_name,
            description=refusal.description,
            result=api.structured_type(status="success", params=result.params, data=data),
        )

    body = result.error + ":\n\n"
    other = success(body)
    left, right = refusal.to_llm_message(), other.to_llm_message()
    check = {
        "same_content": left["content"] == right["content"],
        "same_message": left == right,
        "one_char_differs": left["content"] != success(body + "x").to_llm_message()["content"],
    }
    if other.result.status.value != "success" or other.result.error or not all(check.values()):
        raise ValueError("unexpected log result serialization")
    return {"refusal_status": result.status.value, "other_status": other.result.status.value, **check}


def reproduce(source):
    api = upstream.load(source)
    full = {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "start_time": "2026-01-01T10:00:00Z",
        "end_time": "2026-01-01T10:01:00Z",
        "limit": 12,
        "filter": "error",
        "exclude_filter": None,
    }
    short = {k: v for k, v in full.items() if k != "exclude_filter"}
    cases = {}
    collision = None
    for name, first, retry, blocked in (
        ("same_seven", full, full, True),
        ("limit_only", full, {**full, "limit": 13}, False),
        ("omit_exclude_twice", short, short, False),
    ):
        client, initial_calls = _initial(api, first, full)
        step, call = _retry(api, client, retry, {**full, **retry}, blocked)
        if blocked:
            collision = _collision(api, call)
        cases[name] = {
            "initial_status": "no_data",
            "sent_fields": len(first),
            "saved_fields": len(client["result"]["params"]),
            "retry_fields": len(retry),
            "retry_status": step["status"],
            "initial_backend_calls": initial_calls,
            "retry_backend_calls": step["backend_calls"],
            "backend_calls": initial_calls + step["backend_calls"],
            "refusals": int(step["status"] == "repeat_blocked"),
        }
    return {
        "version": 1,
        "sha": upstream.SHA,
        "synthetic": True,
        "safeguards_enabled": True,
        "cases": cases,
        "backend_calls": sum(row["backend_calls"] for row in cases.values()),
        "refusals": sum(row["refusals"] for row in cases.values()),
        "serializer_collision": collision,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce(args.source)
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except (ValueError, OSError, ImportError, TypeError, KeyError, AttributeError):
        cli.exit(2, "Cannot verify the synthetic log retries or write the report.\n")
    print(json.dumps({key: result[key] for key in ("backend_calls", "refusals")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
