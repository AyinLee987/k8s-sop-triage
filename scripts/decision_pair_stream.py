"""Check when matching replies first become visible and verify the isolated JSONL reader."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import decision_pair, dispatch_review, grading_feedback, holmes_io

_require = dispatch_review._require


def _scan(history, *, observer=None):
    """Emit as soon as the last outstanding reply arrives, without the next message."""
    prefix, pending = [], set()
    turn = 0
    for message in history:
        prefix.append(message)
        if message["role"] == "assistant":
            _require(not pending)
            calls = message["tool_calls"]
            pending = {c["id"] for c in calls}
            _require(pending and len(pending) == len(calls))
            turn += 1
        elif message["role"] == "tool":
            pending.remove(message["tool_call_id"])
            if not pending:
                note = (observer or decision_pair.inspect)(prefix)
                _require(note["state"] == "reviewed" and note["through_turn"] == turn)
                line = (
                    json.dumps(prefix, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
                    + b"\n"
                )
                yield line, note
        else:
            _require(not turn)
    _require(turn and not pending)


def _session(history):
    rows = list(_scan(history))
    payload = b"".join(line for line, _ in rows)
    cli = str(Path(__file__).resolve().with_name("dispatch_review.py"))
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", cli, "--jsonl", "--paired-issues"],
        input=payload,
        capture_output=True,
        check=True,
        timeout=120,
    )
    lines = result.stdout.splitlines()
    _require(not result.stderr and len(lines) == len(rows))
    counts = Counter(sessions=1, input_bytes=len(payload), output_bytes=len(result.stdout), batches=len(rows))
    first = None
    for index, ((_, note), raw) in enumerate(zip(rows, lines, strict=True), 1):
        packet = holmes_io.parse_object(raw)
        _require(holmes_io._same_json(packet, {"sequence": index, "review": note}))
        counts["equal"] += 1
        if note["matches"]:
            first = first or index
            counts["positive_batches"] += 1
            for match in note["matches"]:
                _require(match["support"] in ("specific", "compatible"))
                counts[match["support"]] += 1
    if first:
        counts["ever"] += 1
        counts["before_last_batch"] += int(first < len(rows))
        counts["remaining_batches"] += len(rows) - first
    return counts


def collect():
    sources = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(s.name for s in sources) == trajectory_cost.FILES)
    counts = Counter()
    for path in sources:
        record = holmes_io.read_response(path)
        _require(not grading_feedback.FIELDS.intersection(record))
        _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
        messages = holmes_io.evidence_history(record)
        _require(messages and holmes_io.terminal_problem(record, record.get("result")) is None)
        _require(messages[-1]["role"] == "assistant" and not messages[-1].get("tool_calls"))
        counts.update(_session(iter(messages[:-1])))
    _require(counts["sessions"] == len(sources))
    return {"version": 1, "extra_model_calls": 0, "counts": counts}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - do not expose input or subprocess logs
        raise SystemExit("Could not verify completed batch summaries.") from None
