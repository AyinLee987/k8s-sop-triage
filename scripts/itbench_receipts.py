"""Passive coordinates for shell receipts in public ITBench SRE sessions.

No subprocess, replay, command interpretation, judge files or response text.
Use only structural events, exact call IDs and explicit integer exit metadata.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from bisect import bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import holmes_io
from triage.redecision import require

SOURCE = "ibm-research/ITBench-Trajectories"
REV = "c3093ee33b4f16a8eed97ade1266d0d7e88b2dec"
ROOT = "ReAct-Agent-Trajectories/OpenAI-GPT-OSS-120B/sre"
_LIMIT = 512000


def _object(text):
    if isinstance(text, str):
        try:
            return holmes_io.parse_object(text)
        except (ValueError, RecursionError, OverflowError):
            pass
    return None


def _status(text):
    envelope = _object(text)
    meta = envelope.get("metadata") if envelope else None
    code = meta.get("exit_code") if isinstance(meta, dict) else None
    if type(code) is not int or not isinstance(envelope.get("output"), str):
        return "unknown"
    return "zero" if code == 0 else "nonzero"


@dataclass
class _Call:
    issued: int
    line: int
    segment: int
    context: int
    key: str = field(repr=False)
    shell: bool
    arguments: str | None = field(repr=False)
    status: str = "unknown"
    receipt: int | None = None


def _relation(source, later):
    left, right = _object(source.arguments), _object(later.arguments)
    if not left or not right:
        return "unknown"
    return "same" if holmes_io._same_json(left, right) else "changed"


def _complete(record):
    # Archived response items often omit status. An explicit non-final state
    # on either layer overrides that convention, even for an apparent EOF.
    return all(part.get("status", "completed") == "completed" for part in (record, record["payload"]))


def _events(records):
    calls = []
    incomplete = set()
    replies = defaultdict(list)
    stats = Counter()
    barriers = []
    notices = []
    segment = context = 0
    active = False
    for line, event in enumerate(records, 1):
        require(isinstance(event, dict))
        outer = event.get("type")
        if outer == "turn_context":
            context = line
            continue
        payload = event.get("payload")
        require(isinstance(payload, dict))
        kind = payload.get("type")
        if outer == "compacted" or (
            outer == "event_msg" and kind in ("user_message", "turn_aborted", "task_complete")
        ):
            barriers.append(line)
            active = outer == "event_msg" and kind == "user_message"
            segment = line if active else 0
            continue
        if outer == "event_msg" and kind == "agent_message":
            notices.append(line)
            continue
        if outer != "response_item" or kind not in ("function_call", "function_call_output"):
            continue
        key = payload.get("call_id")
        if not isinstance(key, str) or not key.strip():
            stats["missing_id"] += 1
            if kind == "function_call_output":
                continue
            key = ""
        complete = _complete(event)
        if not complete:
            incomplete.add(key)
        if kind == "function_call":
            shell = payload.get("name") == "shell"
            # Retain only arguments needed for in-memory equality, never return them.
            calls.append(
                _Call(
                    len(calls) + 1,
                    line,
                    segment,
                    context,
                    key,
                    shell,
                    payload.get("arguments") if shell and complete else None,
                )
            )
        else:
            replies[key].append((line, segment, _status(payload.get("output"))))
    ids = Counter(c.key for c in calls)
    stats["orphan_outputs"] = sum(len(r) for k, r in replies.items() if not ids[k])
    stats["calls"] = len(calls)
    stats["outputs"] = sum(map(len, replies.values()))
    stats["agent_message_events"] = len(notices)
    for c in calls:
        results = replies.get(c.key, [])
        if not c.key or ids[c.key] != 1 or len(results) != 1:
            stats["unbound_calls"] += 1
        elif c.key in incomplete:
            stats["incomplete_calls"] += 1
        elif not c.segment or results[0][1] != c.segment or results[0][0] <= c.line:
            stats["invalid_order_or_segment"] += 1
        else:
            c.receipt, _, c.status = results[0]
            stats["paired_calls"] += 1
    return [c for c in calls if c.shell], barriers, notices, stats


def _next(numbers, line):
    n = bisect_right(numbers, line)
    return numbers[n] if n < len(numbers) else None


def scan(records):
    """Keep issue order. Never skip a missing, parallel or ambiguous successor."""
    return _scan(*_events(records))


def _scan(shells, barriers, notices, stats):
    lines = [c.line for c in shells]
    stats["sessions"] = 1
    stats["shells"] = len(shells)
    positions = []
    for i, c in enumerate(shells):
        stats["shell_" + c.status] += 1
        if c.status != "nonzero":
            continue
        assumed = shells[i + 1] if i + 1 < len(shells) else None
        if assumed and assumed.line < c.receipt:
            stats["adjacent_already_issued"] += 1
        boundary = _next(barriers, c.receipt)
        notice = _next(notices, c.receipt)
        if notice and (not boundary or notice < boundary):
            stats["later_agent_event"] += 1
        n = bisect_right(lines, c.receipt)
        item = {
            "issued": c.issued,
            "line": c.line,
            "receipt": c.receipt,
            "next": None,
            "state": "boundary" if boundary else "none",
            "relation": "unknown",
        }
        if n < len(shells) and shells[n].segment == c.segment:
            later = shells[n]
            item["next"] = later.issued
            if later.context <= c.receipt:
                item["state"] = "same_context"
            else:
                item["state"] = later.status
                item["relation"] = _relation(c, later)
        positions.append(item)
    stats["sessions_with_nonzero"] = int(bool(positions))
    links = Counter()
    for item in positions:
        stats["next_" + item["state"]] += 1
        if item["state"] in ("zero", "nonzero", "unknown"):
            links[item["next"]] += 1
            stats["args_" + item["relation"]] += 1
            stats["pairs_" + item["relation"] + "_" + item["state"]] += 1
    stats["distinct_next"] = len(links)
    stats["extra_links"] = sum(links.values()) - len(links)
    require(
        sum(stats["next_" + k] for k in ("zero", "nonzero", "unknown", "boundary", "none", "same_context"))
        == stats["shell_nonzero"]
    )
    return {"counts": dict(sorted(stats.items())), "positions": positions}


def _download(url, limit):
    with urllib.request.urlopen(url, timeout=20) as reply:
        body = reply.read(limit + 1)
        require(len(body) <= limit)
        return body


def _manifest():
    url = f"https://huggingface.co/api/datasets/{SOURCE}/tree/{REV}/{ROOT}?recursive=true"
    tree = holmes_io.parse_json(_download(url, 1_000_000))
    selected = {}
    for entry in tree:
        match = re.fullmatch(
            re.escape(ROOT) + r"/Scenario-([1-9][0-9]*)/([123])/session\.jsonl", entry["path"]
        )
        if match:
            key = tuple(map(int, match.groups()))
            require(key not in selected and entry["type"] == "file")
            require(type(entry["size"]) is int and 0 < entry["size"] <= _LIMIT)
            require(re.fullmatch("[a-f0-9]{40}", entry["oid"]))
            selected[key] = (entry["path"], entry["size"], entry["oid"])
    require(len(selected) == 105 and len({key[0] for key in selected}) == 35)
    return selected


def _session(entry, *, analyze=scan):
    name, size, oid = entry
    raw = _download(f"https://huggingface.co/datasets/{SOURCE}/resolve/{REV}/{name}", size)
    # Compare the Git blob identifier in the pinned file manifest.
    header = f"blob {size}\0".encode()
    require(len(raw) == size and hashlib.sha1(header + raw, usedforsecurity=False).hexdigest() == oid)
    return analyze(holmes_io.parse_object(line) for line in raw.splitlines() if line.strip())


def collect(*, pilot, analyze=scan):
    manifest = _manifest()
    groups = {"pilot": Counter(), "remaining": Counter()}
    keys = [k for k in sorted(manifest) if k[0] == 1 or not pilot]
    require(len(keys) == (3 if pilot else 105))
    with ThreadPoolExecutor(max_workers=3) as pool:
        process = partial(_session, analyze=analyze)
        for k, result in zip(keys, pool.map(process, [manifest[k] for k in keys]), strict=True):
            groups["pilot" if k[0] == 1 else "remaining"].update(result["counts"])
    return {
        "source": SOURCE,
        "revision": REV,
        "attribution": "ITBench Team (IBM Research), CC BY-NC 4.0",
        "sessions": len(keys),
        "groups": {k: dict(sorted(v.items())) for k, v in groups.items() if v},
    }


def main(argv=None, *, analyze=scan, description=__doc__):
    cli = argparse.ArgumentParser(description=description, allow_abbrev=False)
    cli.add_argument(
        "--fetch",
        choices=["pilot", "all"],
        required=True,
        help="Read pinned public CC BY-NC 4.0 SRE sessions in memory. No archive written.",
    )
    args = cli.parse_args(argv)
    try:
        report = collect(pilot=args.fetch == "pilot", analyze=analyze)
    except Exception:  # noqa: BLE001 - malformed records and transport errors must not echo input
        cli.exit(2, "Unable to verify complete public session set.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
