"""Exact, sequential tie handling under a small shared retry budget. Only the verified FL cohort."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from fractions import Fraction
from itertools import permutations
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_retry as base
from triage import retry_queue as queue

_BUDGETS = (1, 2, 4)


def _frontier(histories, states, policy):
    """Merge equivalent prefixes and retain their exact probability mass."""
    after = Counter()
    for lengths, weight in states.items():
        seen = tuple(h[:n] for h, n in zip(histories, lengths, strict=True))
        eligible = queue.choices(seen, policy)
        if not eligible:
            after[lengths] += weight
            continue
        for i in eligible:
            following = lengths[:i] + (lengths[i] + 1,) + lengths[i + 1 :]
            after[following] += weight / len(eligible)
    base._require(sum(after.values()) == 1)
    return after


def freeze(screens, *, policies=queue.POLICIES):
    """Calculate selection indices for every reachable budget state before loading grades."""
    pools = base._questions(screens)
    plans = {}
    for order in permutations(base._ORDER):
        histories = tuple(tuple(pool[i].group for i in order) for pool in pools)
        for policy in policies:
            states = {(1,) * len(pools): Fraction(1)}
            for step in range(1, max(_BUDGETS) + 1):
                states = _frontier(histories, states, policy)
                if step not in _BUDGETS:
                    continue
                cases = []
                for lengths, mass in states.items():
                    seen = tuple(
                        tuple(pool[i] for i in order[:n]) for pool, n in zip(pools, lengths, strict=True)
                    )
                    groups = tuple(tuple(c.group for c in slots) for slots in seen)
                    fallback = tuple(queue.selected(g) for g in groups)
                    readable = tuple(queue.selected(g, prefer_final=True) for g in groups)
                    cases.append((mass, seen, fallback, readable))
                plans[(order, policy, step)] = tuple(cases)
    return plans


def _answer(seen, selected, labels):
    totals = Counter()
    for slots, index in zip(seen, selected, strict=True):
        first, answer = slots[0], slots[index]
        prior = labels[first.name]["passed"]
        passed = labels[answer.name]["passed"]
        totals["passed"] += passed
        totals["passed_final"] += passed and answer.group in base._FINAL
        totals["extra"] += labels[answer.name]["extra"]
        totals["recovered"] += passed and not prior
        totals["regressed"] += prior and not passed
    totals["improved"] = int(totals["recovered"] > totals["regressed"])
    totals["worse"] = int(totals["regressed"] > totals["recovered"])
    return totals


def _evaluate(cases, labels):
    sums = Counter()
    tokens = []
    weights = Counter()
    for mass, seen, fallback, readable in cases:
        counts = {
            "runs": sum(map(len, seen)),
            "tokens": sum(c.tokens for slots in seen for c in slots),
            "first_tokens": sum(slots[0].tokens for slots in seen),
            "first_passed": sum(labels[slots[0].name]["passed"] for slots in seen),
            "first_passed_final": sum(
                labels[slots[0].name]["passed"] and slots[0].group in base._FINAL for slots in seen
            ),
            "oracle": sum(any(labels[c.name]["passed"] for c in slots) for slots in seen),
            "latest_passed": sum(labels[slots[-1].name]["passed"] for slots in seen),
            "third": sum(len(slots) == 3 for slots in seen),
            **_answer(seen, fallback, labels),
            **{"final_" + k: v for k, v in _answer(seen, readable, labels).items()},
        }
        tokens.append(counts["tokens"])
        weights[str(counts["passed"])] += mass
        for key, value in counts.items():
            sums[key] += mass * value
    base._require(sum(weights.values()) == 1)
    return {
        "terminal_states": len(cases),
        "min_tokens": min(tokens),
        "max_tokens": max(tokens),
        "means": {k: str(v) for k, v in sums.items()},
        "passed_distribution": {k: str(v) for k, v in weights.items()},
    }


def evaluate(plans, labels, expected):
    base._require(type(labels) is dict and labels.keys() == expected)
    for row in labels.values():
        base._require(type(row) is dict and all(type(row.get(k)) is bool for k in ("passed", "extra")))
    return [
        {
            "order": "".join(map(str, order)),
            "policy": policy,
            "budget": budget,
            **_evaluate(cases, labels),
        }
        for (order, policy, budget), cases in plans.items()
    ]


def collect(*, controls=False):
    files = base.cost.sources(base.cost.DEFAULT)
    base._require(tuple(p.name for p in files) == base.cost.FILES and len(set(base.cost.FILES)) == 24)
    screens, digests = base.audit._freeze(files)
    plans = freeze(screens, policies=queue.CONTROLLED if controls else queue.POLICIES)
    labels, checks = base.audit.checked_grades(screens, digests, verify_snapshot=True)
    return {"version": 1, **checks, "plans": evaluate(plans, labels, screens.keys())}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--controls", action="store_true", help="include blind depth-first and uniform allocations"
    )
    args = cli.parse_args(argv)
    try:
        report = collect(controls=args.controls)
        data = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(data)
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
        OSError,
    ):
        cli.error("cannot verify original learning inputs or create a new report")
    print(json.dumps({"plans": len(report["plans"])}))


if __name__ == "__main__":
    main()
