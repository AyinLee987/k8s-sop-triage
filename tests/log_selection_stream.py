"""Compare a tool-only, completed-batch observer to the later archived counts."""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_handoff_replay as handoff

from scripts import decision_pair_stream as stream
from triage import holmes_io, log_selection

_CLI = Path(__file__).resolve().parents[1] / "scripts" / "dispatch_review.py"
_require = stream._require


def _observe(messages):
    # Only decisions and visible tool replies, stopping before the final answer.
    pairs = list(stream._scan(iter(messages[:-1]), observer=log_selection.inspect))
    result = subprocess.run(
        [sys.executable, "-B", "-I", "-S", str(_CLI), "--jsonl", "--log-selection"],
        input=b"".join(line for line, _ in pairs),
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=120,
        check=True,
    )
    _require(not result.stderr)
    positions = {}
    batches = 0
    for i, ((_, note), line) in enumerate(
        zip(pairs, result.stdout.splitlines(), strict=True), 1
    ):
        packet = holmes_io.parse_object(line)
        _require(holmes_io._same_json(packet, {"sequence": i, "review": note}))
        _require(note["through_turn"] == i)
        if note["notices"]:
            batches += 1
        for advice in note["notices"]:
            n = advice["issued"]
            _require(n not in positions)
            positions[n] = (i, advice)
    return len(pairs), batches, positions


def _trace(messages, calls):
    history = handoff.audit._tool_record(messages, calls)["messages"]
    turns, positive, observed = _observe(history)
    verified = handoff._trace(messages, calls)
    expected = {
        p["issued"]: p
        for p in verified
        if p.get("literal_exclude") and p["losses"]["exclude"]
    }
    _require(expected.keys() == observed.keys())
    counts = Counter(batches=turns, with_notices=positive, notices=len(expected))
    counts["zero_removed"] = sum(
        p.get("literal_exclude", False) and not p["losses"]["exclude"] for p in verified
    )
    rows = []
    for n, page in sorted(expected.items()):
        batch, hint = observed[n]
        _require(batch == page["turn"] == page["visible_from"] - 1)
        _require(hint["excluded"] == page["losses"]["exclude"])
        _require(hint["matched"] + page["losses"]["include"] == page["total"])
        _require(
            all(
                hint[k] == page[k]
                for k in ("total", "available", "shown", "multiple_containers")
            )
        )
        counts[page["state"]] += 1
        counts["before_more_tools"] += batch < turns
        counts["out_of_order"] += n != page["returned"]
        rows.append(
            {
                "turn": batch,
                "issued": n,
                "position": hint["position"],
                "returned": page["returned"],
                "matched": hint["matched"],
                "excluded": hint["excluded"],
                "shown": hint["shown"],
                "turns_left": turns - batch,
            }
        )
    return counts, rows


def run():
    audit = handoff.audit
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    counts = Counter()
    affected = []
    for name, records in groups.items():
        for n, (messages, calls) in enumerate(records, 1):
            totals, rows = _trace(messages, calls)
            counts.update(totals)
            counts["traces"] += 1
            if rows:
                affected.append({"source": name, "trace": n, "notices": rows})
    _require(counts["traces"] == 63 and counts["notices"] == 16)
    return {"version": 1, "model_calls": 0, "counts": counts, "affected": affected}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, subprocess.SubprocessError, *handoff.audit.pilots._INVALID):
        sys.exit("Could not verify the completed log batches.")
