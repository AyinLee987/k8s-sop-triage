"""Synthetic step-location audit. Evaluate only after the scenario set has been frozen."""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

import drift_cases_actions
import drift_cases_reports

from triage import decision_drift


def _require(condition):
    if not condition:
        raise ValueError("invalid synthetic step evaluation")


def _key(items):
    locations = tuple((row["turn"], row["issued"]) for row in items)
    return locations


def _score(target, prediction):
    if not target:
        return "false_alarm" if prediction else "quiet"
    if not prediction:
        return "miss"
    return "exact" if set(target) == set(prediction) else "other_step"


def _reference(messages, expected):
    # Step locations must exist, be unique and belong to one tied decision.
    allowed = set()
    n = turn = 0
    for m in messages:
        if m["role"] == "assistant":
            turn += 1
            if not m.get("tool_calls"):
                allowed.add((turn, None))
            for _ in m.get("tool_calls") or ():
                n += 1
                allowed.add((turn, n))
    loc = tuple((t, i) for t, i, _ in expected)
    _require(len(loc) == len(set(loc)) and set(loc) <= allowed and len({t for t, _ in loc}) <= 1)
    return loc


def evaluate(cases):
    names = set()
    prepared = []
    for name, messages, expected, reason in cases:
        _require(name and name not in names and reason.strip())
        names.add(name)
        locations = _reference(messages, expected)
        prepared.append((name, messages, tuple(expected), locations))
    _require(prepared)
    rows = []
    totals = {key: Counter() for key in ("tool_error", "preview", "decision")}
    for name, messages, expected, locations in prepared:
        digest = hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest()
        detected = decision_drift.locate(messages, compacted=False)
        row = {"name": name, "expected": expected, "message_sha256": digest}
        if detected is None:
            for counts in totals.values():
                counts["invalid"] += 1
            row["invalid"] = True
        else:
            first = detected["first"]
            preview = detected["first_preview"]
            predictions = {
                "tool_error": _key(detected["first_error"]),
                "preview": _key([preview] if preview else []),
                "decision": _key(first),
            }
            row["predictions"] = predictions
            for key, guesses in predictions.items():
                totals[key][_score(locations, guesses)] += 1
            actual = [(r["turn"], r["issued"], r["kind"]) for r in first]
            row.update(detected=actual, category_and_position=set(actual) == set(expected))
        rows.append(row)
    return {
        "positive": sum(bool(row["expected"]) for row in rows),
        "negative": sum(not row["expected"] for row in rows),
        "totals": totals,
        "cases": rows,
    }


def run():
    return evaluate([*drift_cases_actions.cases(), *drift_cases_reports.cases()])


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, allow_nan=False))
