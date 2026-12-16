"""Replay conditional retries on the fixed FL pool. Never rewrite or rescore an answer."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import permutations, product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_queue_audit as audit
from scripts import trajectory_cost as cost
from triage import holmes_io

# The relaxed arm deliberately treats a nonfinal report as a stopping point.
# Neither arm treats missing or unverifiable inputs as clean.
_STOP = {"clear": ("none",), "low_priority": ("none", "nonfinal")}
_FINAL = {"none", "tools"}
_KNOWN = _FINAL | {"syntax", "nonfinal"}
_ORDER = (1, 2, 3)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent retry replay")


@dataclass(frozen=True)
class Candidate:
    name: str
    group: str
    tokens: int


@dataclass(frozen=True)
class Attempt:
    seen: tuple[Candidate, ...]
    selected: Candidate
    stopped: bool


def _questions(screens):
    _require(type(screens) is dict and 0 < len(screens) <= 24)
    slots = defaultdict(dict)
    for name, row in screens.items():
        match = isinstance(name, str) and re.fullmatch(r"(FL[0-9]{2})-r([123])\.json", name)
        _require(
            match
            and type(row) is dict
            and type(row.get("group")) is str
            and row["group"] in _KNOWN
            and row.get("priority") is (row["group"] in ("syntax", "tools"))
            and holmes_io.valid_counter(row.get("total_tokens"))
        )
        slots[match[1]][int(match[2])] = Candidate(name, row["group"], row["total_tokens"])
    _require(all(set(pool) == set(_ORDER) for pool in slots.values()))
    return tuple(slots[key] for key in sorted(slots))


def _choose(candidates, stop):
    # The iterator may have unevaluated candidates. Do not consult any after
    # the first eligible answer, even to break a tie on cost.
    seen = []
    for candidate in candidates:
        seen.append(candidate)
        if candidate.group in stop:
            return Attempt(tuple(seen), candidate, True)
    return Attempt(tuple(seen), seen[0], False)


def freeze(screens):
    """Bind all 24 plans before labels are loaded. The repeat order is common to all questions."""
    pools = _questions(screens)
    return {
        (policy, cap, order): tuple(_choose((pool[i] for i in order[:cap]), stop) for pool in pools)
        for policy, stop in _STOP.items()
        for cap in (2, 3)
        for order in permutations(_ORDER)
    }


def _rank(histogram, observed):
    _require(histogram[observed] > 0)
    return {
        "choices": sum(histogram.values()),
        "sum_passed": sum(k * n for k, n in histogram.items()),
        "better": sum(n for k, n in histogram.items() if k > observed),
        "equal": histogram[observed],
        "worse": sum(n for k, n in histogram.items() if k < observed),
    }


def _compare(plan, labels):
    first = [a.seen[0] for a in plan]
    chosen = [a.selected for a in plan]
    latest = [a.seen[-1] for a in plan]

    def passed(c):
        return labels[c.name]["passed"]

    def score(candidates):
        return {
            "passed": sum(passed(c) for c in candidates),
            "extra": sum(labels[c.name]["extra"] for c in candidates),
            "passed_final": sum(passed(c) and c.group in _FINAL for c in candidates),
        }

    # Independent, uniform choice from each question's actual pool. Every
    # joint choice has weight 1 / product(pool sizes), including ties.
    distribution = Counter(sum(passed(c) for c in selection) for selection in product(*(a.seen for a in plan)))
    recovered = sum(not passed(x) and passed(y) for x, y in zip(first, chosen, strict=True))
    regressed = sum(passed(x) and not passed(y) for x, y in zip(first, chosen, strict=True))
    selected = score(chosen)
    baseline = score(first)
    _require(selected["passed"] == baseline["passed"] + recovered - regressed)
    return {
        "first": baseline,
        "first_tokens": sum(c.tokens for c in first),
        "seen": sum(len(a.seen) for a in plan),
        "tokens": sum(c.tokens for a in plan for c in a.seen),
        "exhausted": sum(not a.stopped for a in plan),
        "replaced": sum(a.selected != a.seen[0] for a in plan),
        "recovered": recovered,
        "regressed": regressed,
        "selected": selected,
        "latest": score(latest),
        "same_pool": _rank(distribution, selected["passed"]),
        "oracle": max(distribution),
    }


def _allocate(pools, plan, order, labels, observed):
    # Preserve the count of questions assigned one, two or three attempts.
    # Every assignment takes the latest answer. This removes any fallback
    # to the first answer so that only retry allocation changes.
    depths = sorted(len(a.seen) for a in plan)
    all_allocations = Counter()
    within_tokens = Counter()
    costs = []
    for allocation in product(range(1, max(depths) + 1), repeat=len(depths)):
        if sorted(allocation) != depths:
            continue
        tokens = hits = 0
        for pool, depth in zip(pools, allocation, strict=True):
            tokens += sum(pool[i].tokens for i in order[:depth])
            hits += labels[pool[order[depth - 1]].name]["passed"]
        costs.append(tokens)
        all_allocations[hits] += 1
        if tokens <= observed["tokens"]:
            within_tokens[hits] += 1
    target = observed["latest"]["passed"]
    return {
        "same_counts": _rank(all_allocations, target),
        "within_tokens": _rank(within_tokens, target),
        "min_tokens": min(costs),
        "max_tokens": max(costs),
    }


def _evaluate(screens, plans, labels):
    _require(type(labels) is dict and labels.keys() == screens.keys())
    for row in labels.values():
        _require(type(row) is dict and all(type(row.get(k)) is bool for k in ("passed", "extra")))
    pools = _questions(screens)
    output = []
    for (policy, cap, order), plan in plans.items():
        result = _compare(plan, labels)
        allocation = _allocate(pools, plan, order, labels, result)
        output.append(
            {
                "policy": policy,
                "cap": cap,
                "order": "".join(map(str, order)),
                **result,
                "allocation_latest": allocation,
            }
        )
    return {
        "questions": len(pools),
        "runs": len(screens),
        "total_tokens": sum(c.tokens for pool in pools for c in pool.values()),
        "plans": output,
    }


def collect():
    files = cost.sources(cost.DEFAULT)
    _require(tuple(p.name for p in files) == cost.FILES and len(set(cost.FILES)) == 24)
    screens, digests = audit._freeze(files)
    plans = freeze(screens)
    labels, checks = audit.checked_grades(screens, digests, verify_snapshot=True)
    return {"version": 1, **checks, **_evaluate(screens, plans, labels)}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        report = collect()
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
    print(json.dumps({key: report[key] for key in ("questions", "runs", "total_tokens")}))


if __name__ == "__main__":
    main()
