"""Is there even a public text field for observing acknowledgement after a verified tool issue?

Presence is only an upper bound. Do not infer a correction, mine reasoning,
or assign text to an issue. Exclude the issue turn and terminal report.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import redecision
from triage import decision_drift, dispatch_review, holmes_io
from triage.redecision import require


def positions(history):
    """Use the same public channel as drift_public without invoking its catalog assessment."""
    holmes_io.completed_tools(history)
    submitted, numbers = dispatch_review._inventory(history)
    turns = [m for m in history if m["role"] == "assistant"]
    require(submitted == len(turns) and not turns[-1].get("tool_calls"))
    calls = {}
    public = []
    for t, m in enumerate(turns[:-1], 1):
        require(m.get("tool_calls"))
        for req in m["tool_calls"]:
            calls[numbers[req["id"]]] = t
        body = m.get("content")
        require(body is None or type(body) is str)
        if body and body.strip():
            public.append(t)
    report = decision_drift.locate(history, compacted=False)
    require(report and report["last"] == "answer" and report["turns"] == submitted)
    batches = {}
    for v in decision_drift.verified_actions(report):
        t, n = v["turn"], v["issued"]
        if n is None:
            require(t == submitted)
            continue
        require(type(n) is int and type(t) is int and calls[n] == t)
        batches.setdefault(t, []).append(n)

    windows = []
    for t, seq in sorted(batches.items()):
        # _inventory rejects the next assistant decision before a batch completes.
        # A draft can be verifiable at t but its replies are visible only from t+1.
        later = [p for p in public if t < p < submitted]
        if t + 1 == submitted:
            category = "next_is_answer"
        elif not later:
            category = "silent"
        elif later[0] == t + 1:
            category = "immediate"
        else:
            category = "later_only"
        windows.append({"turn": t, "issued": seq, "category": category, "public_turns": later})
    return {"tool_turns": submitted - 1, "public_turns": public, "batches": windows}


def _tally(batches):
    kinds = Counter(item["category"] for item in batches)
    return {
        "batches": len(batches),
        "actions": sum(len(item["issued"]) for item in batches),
        "tied_batches": sum(len(item["issued"]) > 1 for item in batches),
        "next_is_answer": kinds["next_is_answer"],
        "silent": kinds["silent"],
        "immediate": kinds["immediate"],
        "later_only": kinds["later_only"],
        "any_text": kinds["immediate"] + kinds["later_only"],
        "actions_with_opportunity": sum(len(b["issued"]) for b in batches if b["public_turns"]),
    }


def collect():
    records = {}
    counts = Counter()
    for name, history, _ in redecision.histories():
        require(name not in records)
        record = records[name] = positions(history)
        widths = Counter(p for b in record["batches"] for p in b["public_turns"])
        counts.update(
            runs=1,
            tool_turns=record["tool_turns"],
            public_turns=len(record["public_turns"]),
            unique_turns_after_issue=len(widths),
            shared_turns=sum(v > 1 for v in widths.values()),
        )
    all_batches = [b for r in records.values() for b in r["batches"]]
    first = [r["batches"][0] for r in records.values() if r["batches"]]
    return {"counts": counts, "all": _tally(all_batches), "first": _tally(first), "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never expose raw input on error
        sys.exit("Unable to verify public decision windows.")
