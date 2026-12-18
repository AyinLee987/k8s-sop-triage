"""Evaluate the registered second sample. Never run tools or synthesize replies."""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

import drift_benchmark as scoring
import drift_retest_semantics
import drift_retest_wire

from scripts import decision_drift as cli
from triage import decision_drift

_LOCK = "4b9cf9970351ee412af43f1f9340aed6c80a20b67d1562bc6546828393ca19e4"
_METHODS = ("first_error", "first", "first_issue")


def _locations(cases):
    """Freeze both positive and quiet decisions, including the author's reasons."""
    encoded = json.dumps(cases, sort_keys=True, allow_nan=False).encode()
    if hashlib.sha256(encoded).hexdigest() != _LOCK:
        raise ValueError("Check frozen action examples")
    return [scoring._reference(m, expected) for _, m, expected, _ in cases]


def run():
    cases = [*drift_retest_wire.cases(), *drift_retest_semantics.cases()]
    targets = _locations(cases)
    totals = {name: Counter() for name in _METHODS}
    rows = []
    for (name, history, expected, _), target in zip(cases, targets, strict=True):
        detected = decision_drift.locate(history, compacted=False)
        row = {"name": name, "expected": expected}
        if detected is not None:
            cli._check_steps(history, detected)
            for method in _METHODS:
                row[method] = [(e["turn"], e["issued"], e["kind"]) for e in detected[method]]
                outcome = scoring._score(target, scoring._key(detected[method]))
                totals[method][outcome] += 1
            row["category_and_position"] = set(expected) == set(row["first_issue"])
        else:
            for counts in totals.values():
                counts["invalid"] += 1
            row["invalid"] = True
        rows.append(row)
    return {
        "digest": _LOCK,
        "positive": sum(map(bool, targets)),
        "total": len(rows),
        "totals": totals,
        "cases": rows,
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, allow_nan=False))
