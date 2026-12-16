"""Enumerate the visibility of up to two distinct Charge delays without running the lab."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from itertools import combinations

from . import timing
from . import timing_review as single

# Targets and codes are private lab controls. A decision only sees page names and bands.
NAMES = tuple(timing.EXTENDED.values())[1:]
ARMS = {
    **timing.EXTENDED,
    **{f"P{i}{j}": f"{left}+{right}" for (i, left), (j, right) in combinations(enumerate(NAMES, 1), 2)},
}
PAGES = {**single.PAGES, "residual": ("rpc_uncovered",)}
PLANS = {
    **single.PLANS,
    "client_plus": ("client", "server", "residual"),
    "server_plus": ("server", "client", "residual"),
}


def locations(target):
    return frozenset() if target == "normal" else frozenset(target.split("+"))


def pattern(target):
    """Long bands for the ideal experiment only. All other work combined must be short."""
    spans = locations(target)
    keys = set().union(*(single.SIGNALS[k] for k in spans))
    if "rpc_residual" in spans:
        keys.add("rpc_uncovered")
    return keys


HYPOTHESES = {name: pattern(name) for name in ARMS.values()}


def investigate(initial, query, plan):
    """Never select a hypothesis space from the run's condition count or earlier answers."""
    return single._narrow(initial, query, PLANS[plan], PAGES, HYPOTHESES)


def compare(initial, query):
    answers = {plan: investigate(initial, query, plan) for plan in PLANS}
    for plan in ("client_first", "server_first"):
        answers["single_" + plan] = single.investigate(initial, query, plan)
    return answers


def outcome(decision, target):
    if decision is None:
        return "abstained"
    if decision == target:
        return "exact"
    if decision != "normal" and locations(decision) < locations(target):
        return "partial"
    return "wrong"


def score(predictions, targets):
    if not targets or predictions.keys() != targets.keys():
        raise ValueError("missing decisions or targets")
    groups = {}
    for key, answers in predictions.items():
        target = targets[key]
        if target not in HYPOTHESES:
            raise ValueError("unknown delay combination")
        kind = ("normal", "single", "pair")[len(locations(target))]
        for plan, answer in answers.items():
            label = outcome(answer["decision"], target)
            for group in ("all", kind):
                stats = groups.setdefault(group, {}).setdefault(
                    plan, Counter(exact=0, partial=0, wrong=0, abstained=0, queries=0, residual=0)
                )
                stats[label] += 1
                stats["queries"] += len(answer["steps"]) - 1
                stats["residual"] += sum(s["page"] == "residual" for s in answer["steps"])
    return groups


def design():
    """Theoretical confusion groups under exact bands. This does not measure the running system."""
    ambiguous = defaultdict(list)
    predictions = {}
    for name, longs in HYPOTHESES.items():
        pages = {
            page: {key: "long" if key in longs else "short" for key in keys} for page, keys in PAGES.items()
        }
        predictions[name] = compare(pages["initial"], pages.get)
        ambiguous[tuple(sorted(longs - {"rpc_uncovered"}))].append(name)
    return {
        "source": "ideal_bands",
        "conditions": len(predictions),
        "indistinguishable_without_residual": [group for group in ambiguous.values() if len(group) > 1],
        "groups": score(predictions, {name: name for name in predictions}),
    }


if __name__ == "__main__":
    print(json.dumps(design(), indent=2))
