"""Run or audit one R169 archive-only handoff, preserving request and return order."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from scripts import harness_session as h
from scripts.harness_probe import cost
from scripts.majority_session import _run
from triage import checkout_resource_reader as reader

READER = Path(reader.__file__).resolve()
SHAPE = h.schema(text="string")
_MALFORMED = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
    OverflowError,
)


def args_for(folder):
    cmd = h.arguments(folder, h.EXECUTOR, True)
    old, new = (json.dumps(p.as_posix()) for p in (h.READER, READER))
    slots = [
        i
        for i, arg in enumerate(cmd)
        if arg and arg.startswith("mcp_servers.archive.args=")
    ]
    if len(slots) != 1 or cmd[slots[0]].count(old) != 1:
        raise ValueError("unknown archive command")
    cmd[slots[0]] = cmd[slots[0]].replace(old, new)
    return cmd


def _usage(events, seconds):
    turns = [ev["usage"] for ev in events if ev["type"] == "turn.completed"]
    if len(turns) != 1:
        raise ValueError("missing turn")
    used = turns[0]
    tokens = (
        used["input_tokens"],
        used["output_tokens"],
        used.get("cached_input_tokens", 0),
    )
    if (
        any(type(n) is not int or n < 0 for n in tokens)
        or tokens[2] > tokens[0]
        or type(seconds) not in (int, float)
        or not math.isfinite(seconds)
        or seconds < 0
    ):
        raise ValueError("invalid usage")
    return cost({"usage": used, "seconds": seconds})


def _turn(events):
    """Batch refers to the enclosing exec's start, never a completion or ledger slot."""
    prefix = [e["type"] for e in events[:2]]
    if (
        prefix != ["thread.started", "turn.started"]
        or events[-1]["type"] != "turn.completed"
    ):
        raise ValueError("invalid turn")
    calls, active, batches, seen = [], {}, {}, set()
    final = None
    for pos, ev in enumerate(events[2:-1], 2):
        stage = ev["type"]
        if final is not None or stage not in (
            "item.started",
            "item.updated",
            "item.completed",
        ):
            raise ValueError("unexpected event")
        item = ev["item"]
        kind = item["type"]
        if kind in ("reasoning", "todo_list"):
            continue
        if kind == "agent_message":
            if stage == "item.completed" and item.get("phase") in (
                None,
                "final_answer",
            ):
                final = item["text"]
                if not isinstance(final, str):
                    raise ValueError("invalid final message")
            continue
        outer = kind == "tool_call" and item["tool"] == "exec"
        if not outer and (
            kind != "mcp_tool_call"
            or (item["server"], item["tool"]) != ("archive", "receipt")
        ):
            raise ValueError("unexpected tool")
        key = item["id"]
        if not isinstance(key, str) or not key:
            raise ValueError("missing call id")
        if stage == "item.started":
            if key in seen:
                raise ValueError("duplicate start")
            seen.add(key)
            if outer:
                batches[key] = pos
                continue
            if item["status"] != "in_progress":
                raise ValueError("bad start")
            args = item["arguments"]
            page = args.get("issued") if isinstance(args, dict) else None
            row = {
                "issued": page if type(page) is int else None,
                "ok": False,
                "start": pos,
                "end": -1,
                "batch": min(batches.values(), default=pos),
            }
            active[key] = len(calls)
            calls.append((row, args, None))
        elif outer:
            if key not in batches:
                raise ValueError("orphan exec")
            if stage == "item.completed":
                del batches[key]
        else:
            i = active[key]
            row, args, _ = calls[i]
            if h.encode(item["arguments"]) != h.encode(args):
                raise ValueError("changed arguments")
            if stage == "item.completed":
                del active[key]
                row["end"] = pos
                calls[i] = (row, args, item)
    if batches or active or final is None:
        raise ValueError("incomplete turn")
    return calls, final


def _receipt(call, log, replies, attempt, budget=2):
    row, args, item = call
    page = row["issued"]
    if attempt > budget:
        ok, text = False, "Receipt budget exhausted."
    elif page is None or not 1 <= page <= len(replies) or set(args) != {"issued"}:
        ok, text = False, "Invalid receipt request."
    else:
        ok, text = True, replies[page - 1]
    result = item["result"]
    if (
        log != {"issued": page, "ok": ok, "text": text}
        or type(log["issued"]) is not type(page)
        or log["ok"] is not ok
        or result["content"] != [{"type": "text", "text": text}]
        or result.get("structured_content") is not None
        or result.get("isError", not ok) is not (not ok)
        or item["status"] not in (("completed",) if ok else ("completed", "failed"))
        or (ok and item.get("error"))
    ):
        return False
    row["ok"] = ok
    return True


def _verify(folder, calls, replies, *, budget=2):
    if type(budget) is not int or budget not in (1, 2):
        raise ValueError("invalid receipt budget")
    if {p.name for p in folder.glob("[0-9]*.json")} != {
        f"{i + 1}.json" for i in range(len(calls))
    }:
        raise ValueError("missing or extra receipt")
    # The reader allocates a slot when it receives the request. Overlapping
    # requests can reach the reader in either order, even for identical pages.
    pending = calls.copy()
    for n in range(1, len(calls) + 1):
        log = h.get(folder / f"{n}.json")
        first_end = min(row["end"] for row, _, _ in pending)
        for i, call in enumerate(pending):
            if call[0]["start"] < first_end and _receipt(call, log, replies, n, budget):
                pending.pop(i)
                break
        else:
            raise ValueError("receipt mismatch")
    return [row for row, _, _ in calls]


def one(
    folder: Path, prompt: str, replies: list[str], *, audit: bool
) -> tuple[str | None, dict]:
    """Never launch on audit or replace a failed or incomplete first attempt."""
    if (
        h.EXECUTOR != "gpt-6.2-sol"
        or type(audit) is not bool
        or not isinstance(prompt, str)
        or not prompt.strip()
        or not reader.valid_pages(replies)
    ):
        raise ValueError("invalid session inputs")
    folder = folder.resolve()
    inputs = {
        "schema": SHAPE,
        "replies": replies,
        "input": {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"},
    }
    h.safe(prompt)
    h.safe(h.encode(replies))
    cmd = args_for(folder)
    if not audit and not folder.exists():
        _run(folder, inputs, cmd)

    path = folder / "events.jsonl"
    raw = path.read_bytes() if path.is_file() else b""
    proof = {
        "status": -1,
        "events": hashlib.sha256(raw).hexdigest(),
        "usage": {},
        "issue": "missing",
        "calls": [],
    }
    try:
        log = h.get(folder / "exit.json")
        status = log["status"]
        if status != "timeout" and type(status) is not int:
            raise ValueError("invalid CLI status")
        proof["status"] = status
        if (
            log["args"] != h.digest(cmd)
            or (folder / "library.json").exists()
            or any(h.get(folder / f"{k}.json") != v for k, v in inputs.items())
        ):
            raise ValueError("session inputs changed")
    except FileNotFoundError:
        return None, proof
    try:
        proof["issue"] = (
            "timeout" if status == "timeout" else "exit" if status else "events"
        )
        events = [json.loads(line) for line in raw.splitlines()]
        if not status:
            proof["issue"] = "usage"
        proof["usage"] = _usage(events, log["elapsed"])
        if status:
            return None, proof
        proof["issue"] = "events"
        calls, final = _turn(events)
        proof["issue"] = "receipts"
        proof["calls"] = _verify(folder, calls, replies)
        if len(calls) > 2:
            proof["issue"] = "budget"
            return None, proof
        proof["issue"] = "answer"
        answer = json.loads(final)
        if not isinstance(answer, dict) or set(answer) != {"text"}:
            return None, proof
        text = answer["text"]
        if not isinstance(text, str) or not re.search(
            r"[\u3400-\u4dbf\u4e00-\u9fff]", text
        ):
            return None, proof
        h.safe(text)
        proof["issue"] = ""
        return text, proof
    except _MALFORMED + (FileNotFoundError,):
        return None, proof
