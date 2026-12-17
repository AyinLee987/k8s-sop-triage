"""Check incremental coverage of original learning failures after freezing every review signal."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    decision_overlap,
    dispatch_coverage,
    review_queue_audit,
    trajectory_cost,
)
from triage import holmes_io

_require = dispatch_coverage._require


def _freeze(record):
    decisions = decision_overlap._read(record)
    usage, _ = trajectory_cost.audit(record)
    return {
        "tools": bool(decisions["first_tool"]),
        "answer": bool(decisions["answer"]),
        "monitor": bool(decisions["scope"]),
        "total_tokens": usage["total_tokens"],
    }


def summarize(screens, labels):
    _require(screens and screens.keys() == labels.keys())
    questions = defaultdict(list)
    for name, signals in screens.items():
        q, _, repetition = name.partition("-")
        _require(q and repetition in ("r1.json", "r2.json", "r3.json"))
        _require(type(labels[name]["passed"]) is bool)
        _require(all(type(signals[k]) is bool for k in ("tools", "answer", "monitor")))
        _require(holmes_io.valid_counter(signals["total_tokens"]))
        questions[q].append(name)
    _require(len(questions) <= 8 and all(len(group) == 3 for group in questions.values()))
    all_runs = set(screens)
    tools = {n for n, s in screens.items() if s["tools"]}
    answers = {n for n, s in screens.items() if s["answer"]}
    monitor = {n for n, s in screens.items() if s["monitor"]}
    base = tools | answers
    added = monitor - base
    groups = {
        "all": all_runs,
        "tools": tools,
        "answer": answers,
        "base": base,
        "monitor": monitor,
        "monitor_extra": added,
        "combined": base | added,
        "quiet": all_runs - base - added,
    }
    counts = {key: review_queue_audit._counts(names, screens, labels) for key, names in groups.items()}
    # Hold every original tool/answer selection fixed. Compare adding k of
    # the same question's remaining repeats, not replacing the entire queue.
    remaining = {q: [name for name in pool if name not in base] for q, pool in questions.items()}
    source = {n: {**row, "priority": n in added} for n, row in screens.items() if n not in base}
    plans = review_queue_audit._matched(remaining, counts["monitor_extra"], source, labels)
    public = {k: {f: row[f] for f in ("questions", "runs", "passed", "failed")} for k, row in counts.items()}
    return {"counts": public, "fixed_base_additions": plans}


def collect():
    screens, labels, checks = dispatch_coverage._checked(_freeze)
    return {"version": 1, "historical_edits_executed": 0, **checks, **summarize(screens, labels)}


def main():
    try:
        report = collect()
    except Exception:  # noqa: BLE001 - no raw messages, grades or local paths
        raise SystemExit("Could not verify the fixed review cohort.") from None
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
