"""Compare extra review signals on the original learning cohort, without ranking individual runs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_monitor_value, dispatch_coverage
from triage import decision_review, holmes_io

_require = dispatch_coverage._require
_CONTEXT = ("cart_claim", "cart_gap", "symptom_check", "quote_check", "monitor_check", "exclusion_check")
_SIGNALS = ("dispatch", "receipt", "same_call", "context", "any")


def _observe(notes):
    turns = issued = 0
    offered = set()
    first = {}
    terminal = False
    for note in notes:
        turns += 1
        _require(
            not terminal
            and note.get("state") in ("tools", "answer")
            and type(note["turn"]) is int
            and note["turn"] == turns
        )
        terminal = note["state"] == "answer"
        width = note["requests"]
        _require(type(width) is int and (width == 0 if terminal else width > 0))
        found = set()
        if any(note.get(key) for key in _CONTEXT):
            found.add("context")
        for issue in note["reply_issues"]:
            number = issue["issued"]
            _require(type(number) is int and 1 <= number <= issued)
            found.add("receipt")
            if number in offered:
                found.add("same_call")
        positions = []
        for row in note["notices"]:
            pos = row["position"]
            _require(type(pos) is int and type(row["issued"]) is int and row["issued"] == issued + pos)
            positions.append(pos)
        proposed = note.get("candidate") or {}
        if proposed.get("state") == "candidate":
            positions.append(proposed["position"])
        for pos in positions:
            _require(type(pos) is int and 1 <= pos <= width)
            found.add("dispatch")
            offered.add(issued + pos)
        if found:
            found.add("any")
            for key in found:
                first.setdefault(key, turns)
        issued += width
    _require(terminal)
    return {"turns": turns, "first": {key: first.get(key) for key in _SIGNALS}}


def _freeze(record):
    base = decision_monitor_value._freeze(record)
    messages = holmes_io.evidence_history(record)
    signals = _observe(
        decision_review.review(messages[: i + 1])
        for i, msg in enumerate(messages)
        if msg["role"] == "assistant"
    )
    return {**base, **signals}


def _counts(names, labels):
    failed = sum(not labels[n]["passed"] for n in names)
    return {
        "runs": len(names),
        "questions": len({n.partition("-")[0] for n in names}),
        "failed": failed,
        "passed": len(names) - failed,
    }


def summarize(rows, labels):
    base = decision_monitor_value.summarize(rows, labels)["counts"]["base"]
    remaining = {name for name, row in rows.items() if not row["tools"] and not row["answer"]}
    for row in rows.values():
        first = row["first"]
        _require(type(row["turns"]) is int and row["turns"] >= 1 and first.keys() == set(_SIGNALS))
        _require(all(t is None or type(t) is int and 1 <= t <= row["turns"] for t in first.values()))
        if first["same_call"] is not None:
            _require(
                first["dispatch"]
                and first["receipt"]
                and first["dispatch"] < first["same_call"]
                and first["receipt"] <= first["same_call"]
            )
        _require(
            first["any"] == min((t for k, t in first.items() if k != "any" and t is not None), default=None)
        )
    profiles = {}
    for key in _SIGNALS:
        all_hits = {n for n, row in rows.items() if row["first"][key] is not None}
        extra = all_hits & remaining
        early = {n for n in extra if rows[n]["first"][key] < rows[n]["turns"]}
        profiles[key] = {
            "all": _counts(all_hits, labels),
            "added": _counts(extra, labels),
            "added_before_answer": _counts(early, labels),
        }
    return {
        "base": base,
        "outside": _counts(remaining, labels),
        "profiles": profiles,
        "decisions": sum(row["turns"] for row in rows.values()),
    }


def collect():
    rows, labels, checks = dispatch_coverage._checked(_freeze)
    return {"version": 1, "historical_edits_executed": 0, **checks, **summarize(rows, labels)}


def main():
    try:
        result = collect()
    except Exception:  # noqa: BLE001 - no per-investigation output
        raise SystemExit("Could not verify incremental review counts.") from None
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
