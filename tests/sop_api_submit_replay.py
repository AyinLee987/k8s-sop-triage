"""Compare a first free submission against an identical direct, schema-complete answer."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from sop_api_selector_replay import CLEAR, CONTROLS, DECISION, GENUINE, run

from triage.llm import ChatResult

INVESTIGATE = {"decision": "investigate"}
FORM = {**CLEAR, "object": {}, "cause": "未发现故障", "evidence": [], "unknowns": []}
WRONG = {
    "status": "root_cause_found",
    "cause_category": "service_misconfigured",
    "object": {"kind": "Service", "name": "redis"},
}
GUARDS = (
    "direct_mixed",
    "direct_refusal",
    "direct_extra",
    "mixed",
    "second_submit",
    "content",
    "cited",
    "qualified",
    "alternative",
    "after_tool",
    "after_nudge",
    "no_submit",
    "ambiguous",
    "reason",
    "raw_disagrees",
    "refused",
    "unexpected",
)


def submit(data, tag="final"):
    return {"id": tag, "name": "submit_diagnosis", "arguments": data}


def packet(variant):
    first = ChatResult(json.dumps(INVESTIGATE))
    action = {"id": "r1", "name": "get_service", "arguments": {"name": "api"}}
    last = ChatResult("", [submit(FORM)])
    if variant == "direct":
        return [ChatResult(json.dumps(FORM))]
    if variant == "direct_mixed":
        return [ChatResult(json.dumps(DECISION), [action])]
    if variant == "direct_refusal":
        return [ChatResult(json.dumps(DECISION), [], {"content": json.dumps(DECISION), "refusal": "blocked"})]
    if variant == "direct_extra":
        return [ChatResult(json.dumps({**FORM, "unknowns": ["unread logs"]}))]
    if variant == "short":
        last = ChatResult("", [submit(CLEAR)])
    if variant == "mixed":
        last.tool_calls.append(action)
    if variant == "second_submit":
        last.tool_calls.append(submit(WRONG, "another"))
    if variant == "content":
        last.content = "Unresolved"
    if variant == "cited":
        last.tool_calls = [submit({**FORM, "evidence": ["more information"]})]
    if variant == "qualified":
        last.tool_calls = [submit({**FORM, "unknowns": ["more information"]})]
    if variant == "alternative":
        last.tool_calls = [submit(WRONG)]
    if variant == "after_tool":
        return [first, ChatResult("", [action]), last]
    if variant == "after_nudge":
        return [first, ChatResult("thinking"), last]
    if variant == "no_submit":
        return [first, ChatResult("thinking"), ChatResult(json.dumps(CLEAR))]
    if variant == "ambiguous":
        first = ChatResult('{"decision":"no_fault","decision":"investigate"}')
    if variant == "reason":
        first = ChatResult(json.dumps({**INVESTIGATE, "reason": "competing lead"}))
    if variant == "unexpected":
        first = ChatResult(json.dumps(INVESTIGATE), [action])
    if variant in ("raw", "raw_disagrees", "refused"):
        raw = json.dumps(WRONG if variant == "raw_disagrees" else FORM)
        last.raw_message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "final", "type": "function", "function": {"name": "submit_diagnosis", "arguments": raw}}
            ],
        }
        if variant == "refused":
            last.raw_message["refusal"] = "blocked"
    return [first, last]


def compare(mode, variant, symptom="API requests fail"):
    base, left, a = run(mode, None, False, script=packet(variant), symptom=symptom)
    result, right, b = run(mode, None, True, script=packet(variant), symptom=symptom)
    assert a.seen == b.seen and sorted(left.runner.calls) == sorted(right.runner.calls)
    for field in ("model_calls", "tool_calls", "duplicate_calls"):
        assert getattr(left.budget, field) == getattr(right.budget, field)
    d = result.diagnosis
    return {
        "changed": base != result,
        "located": d.cause_category == "service_misconfigured" and (d.object or {}).get("name") == "api",
        "reads": len(right.runner.calls),
        "calls": right.budget.tool_calls,
        "model": right.budget.model_calls,
    }


def collect():
    return {
        "positive": {f"{m}/{v}": compare(m, v) for m in GENUINE for v in ("direct", "short", "form", "raw")},
        "controls": {m: compare(m, "form") for m in CONTROLS},
        "guards": {v: compare("original", v) for v in GUARDS},
    }


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
