"""Count early, retractable scope checks on completed, untouched learning prefixes."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    dispatch_review,
    grading_feedback,
    holmes_io,
    monitor_log_scope,
    symptom_scope,
)

_require = dispatch_review._require


def _timeline(messages, *, capture=None):
    """Do not wait for the next assistant message to tell us that a batch finished."""
    prefix, pending, notes = [], set(), []
    for msg in messages:
        prefix.append(msg)
        role = msg["role"]
        if role == "assistant":
            _require(not pending)
            batch = msg.get("tool_calls") or []
            pending = {r["id"] for r in batch}
            _require(pending and len(pending) == len(batch))
        elif role == "tool":
            pending.remove(msg["tool_call_id"])
            if pending:
                continue
            dispatch_review._inventory(prefix, complete=True)
            note = monitor_log_scope.review(prefix)
            if note:
                _require(note["through_turn"] == len(notes) + 1)
                _require(sum(r["distinct"] for r in note["sources"]) == note["visible_5xx"])
                _require(note["visible_5xx"] - note["monitor_5xx"] == note["unaccounted_min"] > 0)
            if capture is not None:
                capture.append(
                    json.dumps(prefix, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
                    + b"\n"
                )
            notes.append(note)
        else:
            _require(not pending and not notes)
    _require(not pending and notes)
    return notes


def _aggregate(timeline):
    first = next((i for i, note in enumerate(timeline) if note), None)
    last = timeline[-1]
    counts = Counter(
        investigations=1,
        batches=len(timeline),
        positive_snapshots=sum(map(bool, timeline)),
        ever=int(first is not None),
        retractions=sum(bool(left and not right) for left, right in pairwise(timeline)),
        final=int(bool(last)),
    )
    if last:
        remaining = len(timeline) - first - 1
        counts.update(
            initial_zero=int(last["monitor_5xx"] == 0),
            initial_positive=int(last["monitor_5xx"] > 0),
            before_last_batch=int(remaining > 0),
            remaining_batches=remaining,
            visible_5xx=last["visible_5xx"],
            monitor_5xx=last["monitor_5xx"],
            unaccounted_min=last["unaccounted_min"],
        )
    return counts


def _stream(lines, timeline):
    """One isolated process per investigation. Only visible prefixes on a local pipe."""
    command = [
        sys.executable,
        "-I",
        "-B",
        "-S",
        str(Path(__file__).resolve().with_name("dispatch_review.py")),
        "--jsonl",
        "--monitor-scope",
    ]
    _require(len(lines) == len(timeline) > 0)
    reply = subprocess.run(command, input=b"".join(lines), capture_output=True, check=True, timeout=120)
    rows = reply.stdout.splitlines()
    _require(not reply.stderr and len(rows) == len(lines))
    totals = Counter(input_bytes=sum(map(len, lines)), output_bytes=len(reply.stdout), sessions=1)
    for index, (line, row, note) in enumerate(zip(lines, rows, timeline, strict=True), 1):
        packet = holmes_io.parse_object(row)
        direct = monitor_log_scope.inspect(holmes_io.parse_json(line))
        _require(direct["state"] in ("no_verified_excess", "check_scope"))
        _require(direct["through_turn"] == index)
        _require(holmes_io._same_json(packet, {"sequence": index, "review": direct}))
        _require(holmes_io._same_json(note, direct if direct["state"] == "check_scope" else None))
        totals["equal"] += 1
        totals[direct["state"]] += 1
    return totals


def audit(*, stream=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    counts = Counter()
    wire = Counter()
    for path in paths:
        raw = holmes_io.read_response(path)
        _require(not grading_feedback.FIELDS.intersection(raw))
        _require(type(raw.get("num_compactions", 0)) is int and not raw.get("num_compactions"))
        messages = holmes_io.evidence_history(raw)
        _require(messages and holmes_io.terminal_problem(raw, raw.get("result")) is None)
        history = messages[:-1]
        lines = [] if stream else None
        timeline = _timeline(iter(history), capture=lines)
        if stream:
            wire.update(_stream(lines, timeline))
        counts.update(_aggregate(timeline))
        # The full-history template check does not participate in the detection.
        lines = symptom_scope._user_lines({"messages": history})
        markers = [s.removeprefix(symptom_scope.MARKER) for s in lines if s.startswith(symptom_scope.MARKER)]
        _require(len(markers) == 1 and symptom_scope.SUMMARY.fullmatch(markers[0]))
        _require(monitor_log_scope._summary(history))
        counts["validated_legacy_summary"] += 1
    _require(counts["investigations"] == len(paths))
    _require(counts["unaccounted_min"] == counts["visible_5xx"] - counts["monitor_5xx"])
    data = {"version": 1, "original_path": True, "extra_model_calls": 0, "counts": counts}
    if stream:
        _require(wire["equal"] == counts["batches"] and wire["check_scope"] == counts["positive_snapshots"])
        data["stream"] = wire
    return data


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument(
        "--stream", action="store_true", help="also check the isolated completed-batch JSONL protocol"
    )
    args = cli.parse_args(argv)
    try:
        results = audit(stream=args.stream)
    except Exception:  # noqa: BLE001 - suppress historical messages and local paths
        raise SystemExit("Could not verify visible monitor scope.") from None
    print(json.dumps(results, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
