"""Offline check of four named pilot batches. Never feed answers or feedback to a check."""

from __future__ import annotations

import json
import re
import stat
import sys
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
    import log_end_time_replay as replay
else:
    from . import log_end_time_replay as replay

from scripts import dispatch_comparison
from triage import holmes_io, query_review

_V3 = (("EV01", "EV02", "EV03", "EV04", "EV05"), 2)
_PILOTS = {
    "v3-pilot-p2": _V3,
    "v3-pilot-p3": _V3,
    "v4-pilot-cpu": (("FL01", "FV01"), 3),
    "v4-pilot-cpu2": (("FL08", "FV02", "FV07", "FV08"), 3),
}
# In the order above, hash (tag/name + NUL + binary SHA-256) for each Git blob at c5b585ef.
_MANIFEST = "e59a54cb6737987aa4d990a77a82bbe6386632302b27d737bc5c36172cc65e52"
_REASON = {
    "end_only": "literal_end_time",
    "start_only": "literal_start_time",
    "both": "literal_time_bounds",
}
_INVALID = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    RecursionError,
    OverflowError,
)


def _require(condition):
    if not condition:
        raise ValueError("unexpected pilot input")


def _plain(path):
    info = path.lstat()
    _require(not stat.S_ISLNK(info.st_mode))
    _require(
        not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
    return info


def _paths():
    base = ROOT / "results" / "holmes_batch"
    for part in (*reversed(base.parents), base):
        _require(stat.S_ISDIR(_plain(part).st_mode))
    paths = []
    for tag, (ids, repeats) in _PILOTS.items():
        folder = base / tag
        _require(stat.S_ISDIR(_plain(folder).st_mode))
        names = [f"{sid}-r{n}.json" for sid in ids for n in range(1, repeats + 1)]
        # Account for side files without opening them.
        side = {"runs.jsonl", "summary.md"}
        if tag == "v4-pilot-cpu2":
            side.update(f"runs-shard{n}of3.jsonl" for n in (1, 2, 3))
        entries = list(folder.iterdir())
        _require({entry.name for entry in entries} == set(names) | side)
        for entry in entries:
            info = _plain(entry)
            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_size <= 64 * 1024**2
            )
        paths.extend((tag, folder / name) for name in names)
    return paths


def _verified():
    # Verify the entire allowlist before extracting any tool fields. Bind the second read, too.
    files, manifest = {}, sha256()
    for tag, path in _paths():
        digest = sha256(path.read_bytes()).digest()
        files[tag, path] = digest
        manifest.update(f"{tag}/{path.name}".encode("ascii") + b"\0" + digest)
    _require(
        manifest.hexdigest() == _MANIFEST
        and len(set(files.values())) == len(files) == 38
    )
    for (tag, path), digest in files.items():
        raw = path.read_bytes()
        _require(sha256(raw).digest() == digest)
        yield tag, raw


def _array(raw, key, indent):
    # Only the fixed, pretty-printed archive layout. Never fall back to decoding the entire file.
    pad = b" " * indent
    heading = b"\n" + pad + b'"' + key + b'": [\n'
    _require(raw.count(heading) == 1)
    body, end, _ = raw.partition(heading)[2].partition(b"\n" + pad + b"]")
    _require(end)
    return body


def _tools(raw):
    raw = raw.replace(b"\r\n", b"\n")
    archive = holmes_io.parse_json(b"[" + _array(raw, b"tool_calls", 1) + b"]")
    block = _array(raw, b"messages", 1)
    _require(block.startswith(b"  {\n") and block.endswith(b"\n  }"))
    messages = []
    for part in block[4:-4].split(b"\n  },\n  {\n"):
        (role,) = re.findall(
            rb'(?m)^   "role": "(system|developer|user|assistant|tool)",?$', part
        )
        if role == b"tool":
            messages.append(holmes_io.parse_object(b"{" + part + b"}"))
            continue
        # Never decode user, assistant, reasoning or system text.
        msg = {"role": role.decode("ascii")}
        if b'   "tool_calls":' in part:
            _require(role == b"assistant")
            calls = _array(b"\n" + part, b"tool_calls", 3)
            msg["tool_calls"] = holmes_io.parse_json(b"[" + calls + b"]")
        messages.append(msg)
    return messages, archive


def _bounds(request):
    params = query_review._object(request["function"]["arguments"])
    if params is None:
        return "invalid_arguments"
    start, end = (params.get(key) == "null" for key in ("start_time", "end_time"))
    if start and end:
        return "both"
    if start:
        return "start_only"
    return "end_only" if end else "neither"


def _rows(messages, archive):
    # _freeze calls dispatch_review.plan for every prefix ending in an assistant decision.
    order, notices = dispatch_comparison._freeze(messages, static_checks=True)
    requests, replies = holmes_io.completed_tools(messages)
    saved = {call["tool_call_id"]: call for call in archive}
    _require(
        len(order) == len(archive) == len(saved) and saved.keys() == requests.keys()
    )
    for issued, (cid, _, _) in enumerate(order, 1):
        request = requests[cid]
        if request["function"]["name"] != replay._TOOL:
            continue
        reason = notices.get(issued, {}).get("reason")
        try:
            _, status, error = replay._outcome(saved[cid], request, replies[cid])
        except _INVALID:
            # No fallback to a bare archive status or a different reply.
            status, error = "unverified", False
        yield _bounds(request), status, error, reason


def _empty():
    fields = (
        "calls",
        "success",
        "no_data",
        "error",
        "unverified",
        "null_time_error",
        "covered",
        *_REASON.values(),
    )
    return {
        "traces": 0,
        "logs": 0,
        "unverified": 0,
        "null_time_error": 0,
        "covered": 0,
        "by_bounds": {
            k: dict.fromkeys(fields, 0)
            for k in (*_REASON, "neither", "invalid_arguments")
        },
    }


def _count(summary, rows):
    summary["traces"] += 1
    for kind, status, error, reason in rows:
        bucket = summary["by_bounds"][kind]
        bucket["calls"] += 1
        bucket[status] += 1
        if reason in _REASON.values():
            bucket[reason] += 1
        covered = error and kind in _REASON and reason == _REASON[kind]
        bucket["null_time_error"] += int(error)
        bucket["covered"] += int(covered)
        summary["logs"] += 1
        summary["unverified"] += int(status == "unverified")
        summary["null_time_error"] += int(error)
        summary["covered"] += int(covered)


def run():
    batches = {tag: _empty() for tag in _PILOTS}
    total, projections = _empty(), set()
    for tag, raw in _verified():
        messages, archive = _tools(raw)
        projections.add(sha256(json.dumps(messages, sort_keys=True).encode()).digest())
        rows = list(_rows(messages, archive))
        _count(batches[tag], rows)
        _count(total, rows)
    _require(total["traces"] == len(projections) == 38)
    return {
        "by_batch": batches,
        "total": total,
        "unique_files": total["traces"],
        "unique_tool_transcripts": len(projections),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *_INVALID):
        sys.exit("Could not verify pilot calls.")
