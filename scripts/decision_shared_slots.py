"""Compare the same review priorities with a shared budget instead of one slot per question."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import combinations
from math import comb
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_coverage, dispatch_coverage, review_queue_audit
from scripts import decision_review_slots as slots

_require = dispatch_coverage._require


def freeze(screens):
    """Keep names strictly above the boundary and the complete tied pool at it."""
    scores, groups = slots._cohort(screens)
    capacity = len(groups)
    plans = {}
    for policy in slots.POLICIES:
        cutoff = sorted((s[policy] for s in scores.values()), reverse=True)[capacity - 1]
        plans[policy] = (
            frozenset(k for k, s in scores.items() if s[policy] > cutoff),
            frozenset(k for k, s in scores.items() if s[policy] == cutoff),
        )
    return tuple(map(tuple, groups.values())), plans


def _measure(groups, screens, failed, forced, tied):
    k = len(groups) - len(forced)
    _require(0 < k <= len(tied) and forced.isdisjoint(tied) and (forced | tied) <= screens.keys())
    # Each question contributes up to three records. Count distinct tied
    # subsets with the same number of slots, failed records and represented
    # questions together, without expanding all C(24,8) global selections.
    paths = Counter({(0, 0, 0, 0): 1})
    for group in groups:
        fixed = forced.intersection(group)
        pool = tied.intersection(group)
        local = Counter()
        for j in range(min(len(pool), k) + 1):
            for choice in combinations(pool, j):
                review = fixed.union(choice)
                hits = len(failed.intersection(review))
                local[j, hits, int(hits > 0), int(bool(review))] += 1
        updated = Counter()
        for (size, hits, affected, seen), weight in paths.items():
            for (j, n, h, q), count in local.items():
                if size + j <= k:
                    updated[size + j, hits + n, affected + h, seen + q] += weight * count
        paths = updated
    outcomes = {key[1:]: n for key, n in paths.items() if key[0] == k}
    total = sum(outcomes.values())
    _require(total == comb(len(tied), k))

    def summary(i):
        values = [r[i] for r in outcomes]
        return {
            "min": min(values),
            "max": max(values),
            "mean": round(sum(r[i] * n for r, n in outcomes.items()) / total, 3),
        }

    turns = sum(screens[n]["turns"] for n in forced)
    turns += sum(screens[n]["turns"] for n in tied) * k / len(tied)
    return {
        "plans": total,
        "fixed": len(forced),
        "tied": len(tied),
        "take": k,
        "failed": summary(0),
        "failed_questions": summary(1),
        "reviewed_questions": summary(2),
        "mean_turns": round(turns, 2),
        "all_failed_questions": sum(
            n for (_, a, _), n in outcomes.items() if a == sum(bool(failed.intersection(g)) for g in groups)
        ),
    }


def summarize(screens, frozen, labels):
    groups, plans = frozen
    _require(screens.keys() == labels.keys() and tuple(plans) == slots.POLICIES)
    _require(all(type(v["passed"]) is bool for v in labels.values()))
    _require(1 <= len(groups) <= 8 and all(len(g) == 3 for g in groups))
    _require(len(screens) == 3 * len(groups) and set().union(*groups) == screens.keys())
    failed = {n for n, v in labels.items() if not v["passed"]}
    return {
        "runs": len(screens),
        "capacity": len(groups),
        "failures": len(failed),
        "failed_questions": sum(bool(failed.intersection(g)) for g in groups),
        "profiles": {key: _measure(groups, screens, failed, *plan) for key, plan in plans.items()},
    }


def collect():
    screens, digests = dispatch_coverage._screens(decision_coverage._freeze)
    plans = freeze(screens)
    labels, checks = review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    return {"version": 1, "historical_edits_executed": 0, **checks, **summarize(screens, plans, labels)}


if __name__ == "__main__":
    try:
        data = collect()
    except Exception:  # noqa: BLE001 - no history or per-record results
        raise SystemExit("Unable to verify the shared review budget.") from None
    print(json.dumps(data, sort_keys=True, allow_nan=False))
