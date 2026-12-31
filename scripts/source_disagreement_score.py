"""R401. Pair opposite outcomes within one ordered metric-to-trace suggestion."""

from collections import defaultdict
from math import isfinite

PLANS = ("std-top", "raw-top", "drop-top", "std-duo")
STATES = (
    "missing",
    "agree_hit",
    "agree_wrong",
    "metric_only",
    "trace_only",
    "both_wrong",
)


def _pick(a, b, method):
    if method == "metric":
        return a["pick"]
    if method == "trace":
        return b["pick"]
    x, y = a[method], b[method]
    if (
        not all(
            type(gap) in (int, float) and isfinite(gap) and gap > 0 for gap in (x, y)
        )
        or x == y
    ):
        return None
    return (a if x > y else b)["pick"]


def _pair(directions, states, labels, same_fault):
    buckets = defaultdict(lambda: ([], []))
    for direction, keys in directions.items():
        for k in keys:
            if states[k] in ("metric_only", "trace_only"):
                group = direction, labels[k]["fault"] if same_fault else ""
                buckets[group][int(states[k] == "trace_only")].append(k)
    return [
        {"direction": direction, "metric": left, "trace": right}
        for (direction, _), (a, b) in sorted(buckets.items())
        for left, right in zip(sorted(a), sorted(b), strict=False)
    ]


def _plan(items, labels, metric, trace):
    states = {}
    directions = defaultdict(list)
    for k in sorted(items):
        x, y = items[k][metric]["pick"], items[k][trace]["pick"]
        target = labels[k]["service"]
        if not x or not y:
            states[k] = "missing"
        elif x == y:
            states[k] = "agree_hit" if x == target else "agree_wrong"
        else:
            directions[f"{x}>{y}"].append(k)
            states[k] = {x: "metric_only", y: "trace_only"}.get(target, "both_wrong")
    bins = {tag: [k for k, state in states.items() if state == tag] for tag in STATES}
    pairs = _pair(directions, states, labels, False)
    same = _pair(directions, states, labels, True)
    conflict = {k for ids in directions.values() for k in ids}
    policies = {}
    for method in ("metric", "trace", "second", "other"):
        vote = {k: _pick(items[k][metric], items[k][trace], method) for k in conflict}
        hit = {k for k, v in vote.items() if v == labels[k]["service"]}
        skip = {k for k, v in vote.items() if v is None}
        wrong = conflict - hit - skip
        policies[method] = {
            "hit": sorted(hit),
            "wrong": sorted(wrong),
            "abstain": sorted(skip),
            "gain": sorted(hit - set(bins["metric_only"])),
            "loss": sorted(wrong.intersection(bins["metric_only"])),
            "both": sum(p["metric"] in hit and p["trace"] in hit for p in pairs),
            "both_same_fault": sum(
                p["metric"] in hit and p["trace"] in hit for p in same
            ),
        }
    return {
        "n": len(items),
        "states": bins,
        "conflicts": dict(sorted(directions.items())),
        "pairs": pairs,
        "same_fault": same,
        "directions": sorted({p["direction"] for p in pairs}),
        "policies": policies,
    }


def score(items, labels):
    """Only std-top gates a follow-up. An abstention never counts as a loss."""
    if items.keys() != labels.keys():
        raise ValueError("unmatched service labels")
    plans = {name: _plan(items, labels, *name.split("-")) for name in PLANS}
    main = plans["std-top"]
    return {
        "plans": plans,
        "passed": len(main["pairs"]) >= 5 and len(main["directions"]) >= 3,
    }
