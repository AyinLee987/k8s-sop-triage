"""Run or audit isolated majority or route handoffs, without grading decisions."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

from scripts import harness_session as h
from scripts.harness_probe import cost
from triage import majority_receipt, route_receipt

READER = Path(majority_receipt.__file__).resolve()
_MALFORMED = (ValueError, KeyError, TypeError, AttributeError, RecursionError)


def args_for(folder, *, route=False):
    cmd = h.arguments(folder, h.EXECUTOR, True)
    target = Path(route_receipt.__file__).resolve() if route else READER
    old, new = (json.dumps(path.as_posix()) for path in (h.READER, target))
    slots = [
        i
        for i, arg in enumerate(cmd)
        if arg and arg.startswith("mcp_servers.archive.args=")
    ]
    if len(slots) != 1 or cmd[slots[0]].count(old) != 1:
        raise ValueError("unknown archive reader command")
    cmd[slots[0]] = cmd[slots[0]].replace(old, new)
    return cmd


def _run(folder, inputs, cmd):
    folder.mkdir(parents=True)
    (folder / "workspace").mkdir()
    for name, data in inputs.items():
        h.put(folder / f"{name}.json", data)
    start = time.monotonic()
    with (
        (folder / "events.jsonl").open("xb") as out,
        (folder / "err.log").open("xb") as err,
    ):
        try:
            status = subprocess.run(
                cmd,
                cwd=folder / "workspace",
                input=inputs["input"]["prompt"].encode(),
                stdout=out,
                stderr=err,
                timeout=300,
                check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    h.put(
        folder / "exit.json",
        {
            "elapsed": round(time.monotonic() - start, 3),
            "status": status,
            "args": h.digest(cmd),
        },
    )


def _received(folder, raw, events, replies, *, route=False):
    count = 3 if route else 2
    protocol = route_receipt if route else majority_receipt
    decoded = h.decode(raw, folder, True, receipt_count=count)
    reads = decoded["reads"]
    if len(reads) != count or not isinstance(decoded["result"], dict):
        return None
    if {f.name for f in folder.glob("[0-9]*.json")} != {
        f"{i}.json" for i in range(1, count + 1)
    }:
        return None
    calls = []
    finished = False
    for event in events:
        if event.get("type") == "turn.completed" and not finished:
            return None
        if event.get("type") != "item.completed":
            continue
        item = event["item"]
        if item["type"] == "mcp_tool_call":
            if finished:
                return None
            calls.append(item)
        elif item["type"] == "agent_message" and item.get("phase") in (
            None,
            "final_answer",
        ):
            if finished or len(calls) != count:
                return None
            finished = True
    if not finished:
        return None
    for n, (call, log, reply) in enumerate(zip(calls, reads, replies, strict=True), 1):
        args = call["arguments"]
        text = reply["text"]
        if (
            not protocol.validate(args, reply["ticket"], n)
            or not protocol.validate(log["arguments"], reply["ticket"], n)
            or type(log["issued"]) is not int
            or log["ok"] is not True
            or log != {"issued": n, "ok": True, "arguments": args, "text": text}
            or call["result"]["content"] != [{"type": "text", "text": text}]
        ):
            return None
    return (*[log["arguments"] for log in reads], decoded["result"])


def one(
    folder: Path, prompt: str, replies: list, shape: dict, *, audit: bool, route=False
):
    """Return registrations, final object and proof. Never replace an existing attempt."""
    if (
        type(audit) is not bool
        or type(route) is not bool
        or not isinstance(prompt, str)
        or not isinstance(shape, dict)
        or not isinstance(replies, list)
        or len(replies) != (3 if route else 2)
        or not all(
            isinstance(row, dict)
            and set(row) == {"ticket", "text"}
            and isinstance(row["ticket"], str)
            and re.fullmatch(majority_receipt.TICKET, row["ticket"])
            and isinstance(row["text"], str)
            and row["text"]
            for row in replies
        )
        or len({reply["ticket"] for reply in replies}) != len(replies)
        or (route and not route_receipt.valid_replies(replies))
    ):
        raise ValueError("invalid session inputs")
    folder = folder.resolve()
    inputs = {
        "schema": shape,
        "replies": replies,
        "input": {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"},
    }
    h.safe(prompt)
    h.safe(h.encode(replies))
    h.safe(h.encode(shape))
    cmd = args_for(folder, route=route)
    if not audit and not folder.exists():
        _run(folder, inputs, cmd)
    log = h.get(folder / "exit.json")
    if log["args"] != h.digest(cmd) or any(
        h.get(folder / f"{key}.json") != value for key, value in inputs.items()
    ):
        raise ValueError("session inputs changed")
    raw = (folder / "events.jsonl").read_bytes()
    status = log["status"]
    proof = {"events": hashlib.sha256(raw).hexdigest(), "usage": {}, "status": status}
    if status == "timeout":
        return None, proof
    if type(status) is not int:
        raise ValueError("invalid CLI status")
    try:
        events = [json.loads(line) for line in raw.splitlines()]
        usage = [ev["usage"] for ev in events if ev.get("type") == "turn.completed"]
        if len(usage) != 1:
            return None, proof
        used = usage[0]
        if any(
            type(v) is not int or v < 0
            for v in (
                used["input_tokens"],
                used["output_tokens"],
                used.get("cached_input_tokens", 0),
            )
        ):
            return None, proof
        proof["usage"] = cost({"usage": used, "seconds": log["elapsed"]})
        received = (
            _received(folder, raw, events, replies, route=route)
            if status == 0
            else None
        )
        return received, proof
    except _MALFORMED:
        return None, proof
