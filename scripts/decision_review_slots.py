"""Retrospective triage: one investigation per learning question. No labels at selection."""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from itertools import product
from pathlib import Path
from statistics import mean

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_coverage, dispatch_coverage, review_queue_audit
from triage import holmes_io

_require = dispatch_coverage._require
POLICIES = ("uniform", "longest", "tokens", "answer", "draft", "draft_short", "alert_count")


def _score(row):
    first = row["first"]
    turns, tokens = row["turns"], row["total_tokens"]
    _require(type(turns) is int and turns > 0 and holmes_io.valid_counter(tokens))
    _require(row.keys() == {"first", "turns", "total_tokens", "alerts"})
    _require(first.keys() == row["alerts"].keys() == decision_coverage._PROFILES.keys())
    for name, turn in first.items():
        count = row["alerts"][name]
        _require(holmes_io.valid_counter(count) and (turn is None) == (count == 0))
        if turn is not None:
            _require(type(turn) is int and 1 <= turn <= turns - count + 1)
    _require(first["answer_preview"] in (None, turns))
    _require(not first["isolated_fields"] or first["tool_preview"])
    # Use the same three levels across every question. The order makes no
    # use of pass rates, identifiers, the wording of the answer, or tie order.
    rank = (
        3 if first["answer_preview"] else 2 if first["isolated_fields"] else 1 if first["tool_preview"] else 0
    )
    return {
        "uniform": (0,),
        "longest": (turns,),
        "tokens": (tokens,),
        "answer": (int(bool(first["answer_preview"])),),
        "draft": (rank,),
        "draft_short": (rank, -turns),
        "alert_count": (row["alerts"]["observer_or_preview"],),
    }


def _cohort(screens):
    """Group only after each investigation's priority tuple has been frozen."""
    _require(0 < len(screens) <= 24)
    scores = {n: _score(row) for n, row in screens.items()}
    groups = defaultdict(list)
    for n in screens:
        q, _, suffix = n.partition("-")
        _require(q and suffix in ("r1.json", "r2.json", "r3.json"))
        groups[q].append(n)
    _require(all(len(group) == 3 for group in groups.values()))
    return scores, groups


def freeze(screens):
    scores, groups = _cohort(screens)
    plans = {}
    for name in POLICIES:
        choices = []
        for group in groups.values():
            best = max(scores[n][name] for n in group)
            choices.append(tuple(n for n in group if scores[n][name] == best))
        plans[name] = tuple(choices)
    return plans


def _summary(pool, screens, failed):
    outcomes = []
    turns = []
    for selected in product(*pool):
        outcomes.append(sum(n in failed for n in selected))
        turns.append(sum(screens[n]["turns"] for n in selected))
    return {
        "tied_questions": sum(len(row) > 1 for row in pool),
        "plans": len(outcomes),
        "min": min(outcomes),
        "max": max(outcomes),
        "failed_sum": sum(outcomes),
        "mean_failed": round(mean(outcomes), 3),
        "mean_turns": round(mean(turns), 2),
    }


def summarize(screens, plans, labels):
    _require(screens.keys() == labels.keys() and tuple(plans) == POLICIES)
    _require(all(type(v["passed"]) is bool for v in labels.values()))
    all_names = plans["uniform"]
    _require(1 <= len(all_names) <= 8 and all(len(g) == 3 for g in all_names))
    _require(set().union(*all_names) == screens.keys() and len(screens) == 3 * len(all_names))
    failed = {n for n, v in labels.items() if not v["passed"]}
    profiles = {}
    for key, pool in plans.items():
        _require(len(pool) == len(all_names))
        _require(
            all(
                1 <= len(p) == len(set(p)) and set(p) <= set(group)
                for p, group in zip(pool, all_names, strict=True)
            )
        )
        profiles[key] = _summary(pool, screens, failed)
    return {
        "runs": len(screens),
        "capacity": len(all_names),
        "failures": len(failed),
        "turns": sum(r["turns"] for r in screens.values()),
        "ceiling": sum(bool(failed.intersection(group)) for group in all_names),
        "profiles": profiles,
    }


def collect():
    screens, digests = dispatch_coverage._screens(decision_coverage._freeze)
    plans = freeze(screens)
    labels, checks = review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    return {"version": 1, "historical_edits_executed": 0, **checks, **summarize(screens, plans, labels)}


if __name__ == "__main__":
    try:
        data = collect()
    except Exception:  # noqa: BLE001 - only aggregate output
        raise SystemExit("Unable to verify the frozen one-per-question review.") from None
    print(json.dumps(data, sort_keys=True, allow_nan=False))
