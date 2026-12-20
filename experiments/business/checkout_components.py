"""Rank added serial time against a matched cart in two local checkout builds.

The model here assumes an exact reference and nondecreasing component totals.
Do not use this to exclude dependencies on unpaired production traces.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from triage.holmes_io import _same_json
from triage.redecision import require

from . import checkout_context as context

OUTSIDE = "outside_client_spans"
BASE = {"GetCart": 4, "GetProduct": 40, "Convert": 7, "GetQuote": 5, "Charge": 6}
CARTS = (1, 3)


def methods(lines):
    require(type(lines) is int and lines in CARTS)
    return ("GetCart", *("GetProduct", "Convert") * lines, "GetQuote", "Convert", "Charge")


@dataclass(frozen=True)
class View:
    """Direct children up to and including Charge, after checking the parent locally."""

    lines: int
    paid: int
    calls: tuple[tuple[str, int, int], ...]

    def durations(self):
        pending = iter(methods(self.lines))
        require(type(self.paid) is int and self.paid >= 0)
        result = {key: [] for key in BASE}
        prev = 0
        for name, start, end in self.calls:
            require(type(start) is type(end) is int and prev <= start <= end <= self.paid)
            require(name in pending)
            result[name].append(end - start)
            prev = end
        return result


def _leaders(values):
    largest = max(values.values(), default=0)
    if largest <= 0:
        return ()
    return tuple(sorted(k for k, v in values.items() if v == largest))


def _bound(known, gap, complete):
    # Unknown methods and work outside spans share one nonnegative budget.
    # Equality can hide another co-leader.
    if gap < 0 or any(v < 0 for v in known.values()):
        return None
    if complete:
        return _leaders({**known, OUTSIDE: gap})
    if gap and gap >= max(known.values(), default=0):
        return None
    return _leaders(known)


def compare(reference, current):
    """Freeze all choices before consulting the intervention plan."""
    require(reference.lines == current.lines)
    expected = Counter(methods(current.lines))
    prior, now = reference.durations(), current.durations()
    delta = {k: sum(now[k]) - sum(prior[k]) for k in expected}
    known = {k: v for k, v in delta.items() if len(prior[k]) == len(now[k]) == expected[k]}
    gap = current.paid - reference.paid - sum(known.values())
    return {
        "longest": _leaders({k: max(v, default=0) for k, v in now.items()}),
        "total": _leaders({k: sum(v) for k, v in now.items()}),
        "change": _leaders(delta),
        "bounded": _bound(known, gap, known.keys() == expected.keys()),
    }


def view(row):
    require(type(row) is dict and set(row) == {"lines", "paid", "calls"})
    steps = methods(row["lines"])
    entries = row["calls"]
    require(type(entries) is list and len(entries) == len(steps) + 3)
    visible = []
    for name, call in zip(steps, entries[:-3], strict=True):
        require(type(call) is list and len(call) == 3 and type(call[2]) is bool)
        if call[2]:
            visible.append((name, call[0], call[1]))
    return View(row["lines"], row["paid"], tuple(visible))


def plan():
    """Additional milliseconds per direct client method and outside those spans."""
    return [
        {},  # reference
        {},  # second clean cart
        {"GetCart": 120},
        {"GetProduct": 120},
        {"GetProduct": 120, "Charge": 80},
        {"Charge": 60},
        {"GetQuote": 90},
        {"Convert": 120},
        {"Convert": 120},
        {"Charge": 120, "GetProduct": 120},
        {OUTSIDE: 120},
        {"GetProduct": 60, "Convert": 120},
        {"GetProduct": 60, OUTSIDE: 120},
    ]


def expected(n, idx, forward):
    """Build the audit only. Never pass planned values to compare()."""
    steps = methods(n)
    extra = plan()[idx]
    calls = []
    at = 0
    for i, name in enumerate(steps):
        if i == len(steps) - 2:
            at += extra.get(OUTSIDE, 0)
        added = extra.get(name, 0)
        if name == "GetProduct":
            added = added // n if idx == 4 else (added if i == 2 * n - 1 else 0)
        if name == "Convert":
            added = added // (n + 1) if idx == 7 else (added if i == len(steps) - 2 else 0)
        end = at + BASE[name] + added
        calls.append([at, end, forward or name != "Convert"])
        at = end
    return {"lines": n, "paid": at, "calls": [*calls, *[[at, at, True] for _ in range(3)]]}


def loss_grid(rows):
    """Remove each possible subset of current paid-interval children.

    The reference stays complete. These are masks of the same observations,
    not independently sampled failures.
    """
    summarize(rows, True)
    width = len(plan())
    counts = Counter()
    for offset, n in enumerate(CARTS):
        group = rows[offset * width : (offset + 1) * width]
        reference = view(group[0])
        for row, extra in zip(group[1:], plan()[1:], strict=True):
            current = view(row)
            truth = _leaders(extra)
            for mask in range(1 << len(current.calls)):
                kept = tuple(c for i, c in enumerate(current.calls) if mask & (1 << i))
                pick = compare(reference, View(n, current.paid, kept))["bounded"]
                counts["unknown" if pick is None else "exact" if pick == truth else "wrong"] += 1
    return dict(counts)


def summarize(rows, forward):
    width = len(plan())
    require(type(forward) is bool and type(rows) is list and len(rows) == len(CARTS) * width)
    counts = {}
    checked = linked = 0
    for offset, n in enumerate(CARTS):
        group = rows[offset * width : (offset + 1) * width]
        inputs = [view(r) for r in group]
        predictions = [compare(inputs[0], current) for current in inputs[1:]]
        require(_same_json(group, [expected(n, i, forward) for i in range(width)]))
        require((inputs[-2] == inputs[-1]) == (not forward))
        checked += sum(len(r["calls"]) for r in group)
        linked += sum(len(item.calls) for item in inputs)
        for choices, truth in zip(predictions, plan()[1:], strict=True):
            actual = _leaders(truth)
            for rule, pick in choices.items():
                result = counts.setdefault(rule, dict.fromkeys(("exact", "wrong", "unknown"), 0))
                result["unknown" if pick is None else "exact" if pick == actual else "wrong"] += 1
    return {
        "orders": len(rows),
        "scored": len(rows) - len(CARTS),
        "calls": checked,
        "linked_to_paid": linked,
        "methods": counts,
    }


def run(source, reverse=False):
    versions = [True, False] if reverse else [False, True]
    reports = {}
    for forward in versions:
        rows = context._run(source, forward, "TestCheckoutComponents")
        label = "forwarded" if forward else "original"
        reports[label] = summarize(rows, forward)
        if forward:
            reports[label]["masks"] = loss_grid(rows)
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.reverse), sort_keys=True))
