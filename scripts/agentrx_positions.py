"""Recount one AgentRx Table 1 column, then measure where gold critical steps occur.

Offline only. The caller provides the unmodified public JSON. Not an implementation
of the model or a scoring function for generated answers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

SOURCE = (
    "https://raw.githubusercontent.com/microsoft/AgentRx/"
    "7a18c79708e7671be15124460f4f7296107c2a55/data/ground_truth/magentic_one_ground_truth.json"
)
SHA256 = "d10edefb004a2f1e59e8f487a0f0de5f4e6a60c1f2f713b49e6a422402019eae"
# Ordered as in the EMNLP Findings final paper, Table 1, Magentic column.
PERCENT = {
    "Instruction/Plan Adherence Failure": 18.2,
    "Invention of new information": 9.1,
    "Invalid Invocation": 0,
    "Misinterpretation of Tool Output": 34.1,
    "Intent Plan Misalignment": 9.1,
    "Underspecified User Intent": 0,
    "Intent not supported": 6.8,
    "Guardrails Triggered": 20.5,
    "System Failure": 2.3,
}


def positive(n):
    if type(n) is not int or n <= 0:
        raise ValueError("expected a positive integer")
    return n


def position(row):
    """Resolve the annotated ID inside this trajectory before deduplicating steps."""
    found = {}
    for failure in row["failures"]:
        key = positive(failure["failure_id"])
        if key in found or failure["failure_category"] not in PERCENT:
            raise ValueError("ambiguous id or unknown category")
        found[key] = (positive(failure["step_number"]), failure["failure_category"])
    root = row["root_cause"]["failure_id"]
    # Row 8 uses a decimal string for its reference, while its local IDs are integers.
    if isinstance(root, str) and re.fullmatch("[1-9][0-9]*", root):
        root = int(root)
    if positive(root) not in found:
        raise ValueError("unresolved critical id")
    critical, category = found[root]
    return sorted({step for step, _ in found.values()}), critical, category


def summarize(pairs):
    selections = {
        "first": lambda s: s[:1],
        "last": lambda s: s[-1:],
        "first_two": lambda s: s[:2],
        "all": lambda s: s,
    }
    return {
        "trajectories": len(pairs),
        "by_position": {
            name: {
                "includes_critical": sum(critical in choose(steps) for steps, critical in pairs),
                "positions": sum(len(choose(steps)) for steps, _ in pairs),
            }
            for name, choose in selections.items()
        },
        "critical_rank": dict(
            sorted(Counter(steps.index(critical) + 1 for steps, critical in pairs).items())
        ),
    }


def reproduce(path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("expected the pinned AgentRx public file, byte for byte")
    rows = json.loads(raw)
    if len(rows) != 44 or len({row["trajectory_id"] for row in rows}) != 44:
        raise ValueError("unexpected cohort")
    counts = Counter()
    pairs = []
    for row in rows:
        steps, critical, category = position(row)
        pairs.append((steps, critical))
        counts[category] += 1
    if {name: round(100 * counts[name] / len(rows), 1) for name in PERCENT} != PERCENT:
        raise ValueError("Table 1 did not reproduce")
    gaps = [critical - steps[0] for steps, critical in pairs]
    return {
        "table_1_counts": [counts[name] for name in PERCENT],
        "annotations": sum(len(row["failures"]) for row in rows),
        "single": summarize([p for p in pairs if len(p[0]) == 1]),
        "multiple": summarize([p for p in pairs if len(p[0]) > 1]),
        "all": summarize(pairs),
        "step_difference": {"sum": sum(gaps), "max": max(gaps)},
        "first_miss": next(
            {"row": i, "steps": s, "critical": c} for i, (s, c) in enumerate(pairs, 1) if c != s[0]
        ),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", type=Path, help=SOURCE)
    print(json.dumps(reproduce(ap.parse_args().path), indent=2))
