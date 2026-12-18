"""Parseable but incomplete answers must not become diagnoses or tool requests."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, FakeCluster

from triage.budget import Budget
from triage.dry_cost import DryRunMeter
from triage.kube import FakeRunner
from triage.llm import LLMClient
from triage.runner import diagnose_once

ROUTES = ("direct", "submit", "read")
DAMAGED = (
    "length",
    "filtered",
    "other",
    "empty",
    "null",
    "wrong_end",
    "refused",
    "legacy_call",
    "choice_error",
    "message_error",
    "nested_end",
    "choice_refusal",
)
CONTROLS = ("complete", "no_marker", "empty_refusal")


def response(route, mode):
    call = {
        "id": "one",
        "type": "function",
        "function": {
            "name": "submit_diagnosis",
            "arguments": json.dumps({"status": "no_fault_found", "cause_category": "no_fault"}),
        },
    }
    if route == "read":
        call["function"] = {"name": "get_logs", "arguments": json.dumps({"pod": "api-6c9f-a"})}
    msg = {"role": "assistant", "content": None, "tool_calls": [call]}
    if route == "direct":
        msg = {"role": "assistant", "content": json.dumps({"decision": "no_fault"})}
    end = "stop" if route == "direct" else "tool_calls"
    choice = {"message": msg, "finish_reason": end}
    if mode == "length":
        choice["finish_reason"] = "length"
    if mode == "filtered":
        choice["finish_reason"] = "content_filter"
    if mode == "other":
        choice["finish_reason"] = "opaque-marker"
    if mode == "empty":
        choice["finish_reason"] = ""
    if mode == "null":
        choice["finish_reason"] = None
    if mode == "wrong_end":
        choice["finish_reason"] = "tool_calls" if route == "direct" else "stop"
    if mode == "refused":
        msg["refusal"] = "sensitive-marker"
    if mode == "legacy_call":
        msg["function_call"] = {"name": "conflicting request"}
    if mode == "choice_error":
        choice["error"] = {"message": "sensitive-marker"}
    if mode == "message_error":
        msg["error"] = "sensitive-marker"
    if mode == "nested_end":
        msg["finish_reason"] = "length"
    if mode == "choice_refusal":
        choice["refusal"] = "sensitive-marker"
    if mode == "no_marker":
        del choice["finish_reason"]
    if mode == "empty_refusal":
        msg["refusal"] = None
    return {"choices": [choice], "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}


def trial(route, mode, usage=True):
    client = LLMClient("https://example.invalid", "unused", "local-test", max_retries=0)
    first = response(route, mode)
    if not usage:
        del first["usage"]
    replies = [first, response("submit", "complete")]
    runner = FakeRunner(FakeCluster("healthy").handle)
    with TemporaryDirectory() as tmp, patch.object(client, "_post", side_effect=replies):
        path = Path(tmp) / "meter.json"
        model = DryRunMeter(client, 1, 0.3, 1.2, path)
        model.preflight = False
        record = diagnose_once(
            "code" if route == "direct" else "text",
            model,
            runner,
            NS,
            "test",
            "2026-11-20T10:01:00Z",
            0.3,
            1.2,
            budget_factory=Budget,
        )
        bill = json.loads(path.read_bytes())
    assert "sensitive-marker" not in repr((record, bill)) and "opaque-marker" not in repr((record, bill))
    return {
        "accepted": record["diagnosis"]["status"] == "no_fault_found",
        "blocked": bill["blocked_by"] == "model_invalid_response",
        "attempts": bill["attempts"],
        "reads": len(runner.calls),
        "unknown": bill["unknown_attempts"],
        "tokens": bill["prompt_tokens"] + bill["completion_tokens"],
        "stop": record["stop_reason"],
    }


def collect():
    return {r: {m: trial(r, m) for m in (*DAMAGED, *CONTROLS)} for r in ROUTES}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
