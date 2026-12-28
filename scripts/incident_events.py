"""Project public oncall CLI calls and reconcile them with the independent receipt stream."""

import hashlib
import json
import re
from itertools import groupby

from scripts.harness_session import safe

_KEYS = {
    "inspect": {"command", "include", "skip", "take"},
    "handoff": {"stage", "text"},
}
_USAGE = {
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
}


def _require(condition):
    if not condition:
        raise ValueError("invalid event")


def _public(text):
    _require(isinstance(text, str))
    text.encode("utf8")
    safe(text)
    return text


def _args(tool, arguments):
    # Keep the actual public request, including rejected arguments. Never copy arbitrary fields.
    _require(
        tool in _KEYS
        and isinstance(arguments, dict)
        and arguments.keys() <= _KEYS[tool]
    )
    _require(
        all(type(x) in (str, int, float, bool, type(None)) for x in arguments.values())
    )
    return _public(
        json.dumps(arguments, ensure_ascii=False, allow_nan=False, sort_keys=True)
    )


def _response(item):
    _require(item.get("status") in ("completed", "failed"))
    result = item.get("result")
    _require(isinstance(result, dict))
    _require(
        all(result.get(k) is None for k in ("structuredContent", "structured_content"))
    )
    blocks = result.get("content")
    _require(isinstance(blocks, list) and len(blocks) == 1)
    block = blocks[0]
    _require(
        isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )
    flags = [result.get(k, False) for k in ("isError", "is_error")]
    _require(all(type(flag) is bool for flag in flags))
    ok = item["status"] == "completed" and item.get("error") is None and not any(flags)
    return ok, hashlib.sha256(block["text"].encode("utf8")).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def compact(raw: bytes) -> dict:
    """Retain no tool output, executable code, private commentary or raw exception messages.

    start/end number only public MCP boundaries. Calls are listed in start order.
    """
    calls, issues = [], []
    final, usage = "", None
    outer = None
    active, used = {}, set()
    batch = tick = 0
    final_tick = None
    closed = False
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line, object_pairs_hook=_unique)
            _require(isinstance(event, dict) and not closed)
            kind = event["type"]
            if kind in ("thread.started", "turn.started"):
                continue
            if kind in ("turn.failed", "error"):
                issues.append(kind)
                continue
            if kind == "turn.completed":
                closed = True
                counts = event.get("usage")
                if counts is not None:
                    _require(isinstance(counts, dict))
                    usage = {
                        k: v
                        for k, v in counts.items()
                        if k in _USAGE and type(v) is int and v >= 0
                    }
                continue
            _require(kind in ("item.started", "item.completed"))
            start = kind == "item.started"
            item = event["item"]
            _require(isinstance(item, dict))
            name = item["type"]
            if name in ("reasoning", "todo_list"):
                continue
            if name == "agent_message":
                if not start and item.get("phase") in ("final_answer", None):
                    final = ""
                    final = _public(item["text"])
                    final_tick = tick if not active and outer is None else -1
                continue
            if name not in ("tool_call", "mcp_tool_call"):
                issues.append("unexpected_item")
                continue
            uid, tool = item["id"], item["tool"]
            _require(isinstance(uid, str) and uid)
            if start:
                _require(uid not in used)
                used.add(uid)
            if name == "tool_call":
                if tool not in ("exec", "functions.exec") or item.get(
                    "namespace"
                ) not in (None, "functions"):
                    issues.append("unexpected_tool")
                    continue
                _require(not active)
                if start:
                    _require(outer is None)
                    outer = uid
                    batch += 1
                else:
                    _require(outer == uid)
                    outer = None
                    if item.get("status") == "failed" or item.get("error") is not None:
                        issues.append("exec_error")
                continue
            if item.get("server") != "oncall" or tool not in _KEYS:
                issues.append("unexpected_tool")
                continue
            tick += 1
            args = _args(tool, item["arguments"])
            if start:
                _require(item.get("status") == "in_progress")
                if outer is None:
                    if active:
                        issues.append("overlapping_direct_calls")
                    batch += 1
                active[uid] = (tool, args, batch, tick)
            else:
                begun, sent, group, since = active.pop(uid)
                _require((begun, sent) == (tool, args))
                ok, digest = _response(item)
                calls.append(
                    {
                        "tool": tool,
                        "arguments": item["arguments"],
                        "ok": ok,
                        "sha256": digest,
                        "batch": group,
                        "start": since,
                        "end": tick,
                    }
                )
        except (ValueError, TypeError, KeyError, RecursionError):
            issues.append("invalid_event")
    if active or outer is not None:
        issues.append("incomplete_call")
    if final_tick is not None and final_tick != tick:
        issues.append("premature_final")
    calls.sort(key=lambda call: call["start"])
    return {
        "calls": calls,
        "final": final,
        "usage": usage,
        "issues": list(dict.fromkeys(issues)),
    }


def _signature(row):
    tool, ok, digest = row["tool"], row["ok"], row["sha256"]
    _require(type(ok) is bool and re.fullmatch("[0-9a-f]{64}", digest))
    return tool, _args(tool, row["arguments"]), ok, digest


def _match(batch, receipts):
    # The next receipt must have started before the earliest outstanding completion.
    # With identical signatures consume the earliest-ending eligible call first.
    pending = [(row["end"], row["start"], _signature(row)) for row in batch]
    for receipt in receipts:
        cutoff = min(pending)[0]
        signature = _signature(receipt)
        options = [p for p in pending if p[1] < cutoff and p[2] == signature]
        if not options:
            return False
        pending.remove(min(options))
    return not pending


def verify(events, receipts) -> list[str]:
    """Check ordered batches, preserving only the permutations possible inside each batch."""
    issues = []
    try:
        calls = events["calls"]
        _require(isinstance(calls, list) and isinstance(receipts, list))
        if len(calls) != len(receipts):
            issues.append("receipt_count")
        bounds = [v for row in calls for v in (row["start"], row["end"])]
        _require(
            all(type(v) is int and v > 0 for v in bounds)
            and len(set(bounds)) == len(bounds)
            and bounds[::2] == sorted(bounds[::2])
            and all(type(row["batch"]) is int for row in calls)
        )
        previous = last_end = index = 0
        for number, group in groupby(calls, key=lambda r: r["batch"]):
            batch = list(group)
            _require(number > previous)
            _require(all(last_end < r["start"] < r["end"] for r in batch))
            previous, last_end = number, max(r["end"] for r in batch)
            if len(batch) > 1 and any(r["tool"] == "handoff" for r in batch):
                issues.append("shared_handoff")
            if not _match(batch, receipts[index : index + len(batch)]):
                issues.append("receipt_mismatch")
            index += len(batch)
    except (ValueError, TypeError, KeyError, RecursionError):
        issues.append("invalid_ledger")
    return list(dict.fromkeys(issues))
