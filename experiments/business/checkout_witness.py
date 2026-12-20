"""Replayable counterexamples to checkout growth claims under the serial lab contract.

Inputs are ordered client observations only. Every witness assigns one concrete
position to each observed call. Neither the planted delays nor status labels are
available to the search. An alternative is a possibility, never an observation.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from itertools import combinations, permutations

from triage.redecision import require

from . import checkout_changes as changes
from . import checkout_components as lab

KEYS = (*lab.BASE, lab.OUTSIDE)


@dataclass(frozen=True)
class Completion:
    calls: tuple[tuple[str, int, int], ...]
    positions: tuple[int, ...]


def replay(view, path):
    """Independently project the proposed full timeline onto the captured calls."""
    view.durations()
    names = lab.methods(view.lines)
    require(type(path) is Completion and type(path.calls) is type(path.positions) is tuple)
    require(len(path.calls) == len(names) and len(path.positions) == len(view.calls))
    require(all(type(p) is int and 0 <= p < len(names) for p in path.positions))
    require(tuple(sorted(set(path.positions))) == path.positions)
    require(tuple(path.calls[p] for p in path.positions) == view.calls)
    totals = dict.fromkeys(KEYS, 0)
    prior = 0
    for expected, (name, left, right) in zip(names, path.calls, strict=True):
        require(name == expected and type(left) is type(right) is int)
        require(prior <= left <= right <= view.paid)
        totals[name] += right - left
        totals[lab.OUTSIDE] += left - prior
        prior = right
    totals[lab.OUTSIDE] += view.paid - prior
    require(sum(totals.values()) == view.paid)
    return totals


def _fill(view, names, positions, x, y):
    # A gap is wholly assigned to its most favourable admissible owner.
    # On ties leave it outside the client spans if possible.
    result = []
    previous = 0
    for j, p in enumerate((*positions, len(names))):
        next_start = view.calls[j][1] if j < len(view.calls) else view.paid
        start = len(result)
        choices = [(lab.OUTSIDE, None), *((names[i], i) for i in range(start, p))]
        _, owner = max(choices, key=lambda v: (v[0] == x) - (v[0] == y))
        for slot in range(start, p):
            end = next_start if owner == slot else previous
            result.append((names[slot], previous, end))
            previous = end
        if p < len(names):
            result.append(view.calls[j])
            previous = view.calls[j][2]
    return Completion(tuple(result), positions)


def extreme(view, x=None, y=None):
    """Produce a full timeline maximizing duration(x)-duration(y). None denotes zero."""
    require(x in (*KEYS, None) and y in (*KEYS, None))
    view.durations()
    names = lab.methods(view.lines)
    observed = tuple(name for name, _, _ in view.calls)
    best = None
    for positions in combinations(range(len(names)), len(observed)):
        if tuple(names[i] for i in positions) != observed:
            continue
        path = _fill(view, names, positions, x, y)
        totals = replay(view, path)
        value = totals.get(x, 0) - totals.get(y, 0)
        if best is None or value > best[0]:
            best = (value, path)
    require(best and best[0] == changes.envelope(view, True).upper(x, y))
    return best[1]


def growth(ref, now, paths):
    require(ref.lines == now.lines)
    first, second = paths
    before, after = replay(ref, first), replay(now, second)
    return {k: after[k] - before[k] for k in KEYS}


def _challenges(leaders):
    if not leaders:
        for k in KEYS:
            yield k, None
        return
    top = leaders[0]
    yield None, top
    for k in KEYS:
        if k != top:
            yield k, top
            if k in leaders:
                yield top, k


def alternatives(ref, now):
    """Return one feasible pair or two pairs with different positive leader sets."""
    base = extreme(ref), extreme(now)
    leaders = lab._leaders(growth(ref, now, base))
    # A change loses positivity, admits another leader, or breaks an existing tie.
    # Reverse the objective for the reference order. Both orders are independent.
    for x, y in _challenges(leaders):
        other = extreme(ref, y, x), extreme(now, x, y)
        if lab._leaders(growth(ref, now, other)) != leaders:
            return base, other
    return (base,)


def samples():
    # Reconstruct previously checked test-bench fixtures. The truth is used only in scoring.
    extra = lab.plan()
    for n in lab.CARTS:
        views = [lab.view(lab.expected(n, i, False)) for i in range(len(extra))]
        for i, j in permutations(range(len(views)), 2):
            truth = lab._leaders({k: extra[j].get(k, 0) - extra[i].get(k, 0) for k in KEYS})
            yield views[i], views[j], truth


def classify(old, certified, truth):
    if old is None:
        return "unresolved" if certified is None else "newly_provable"
    if certified is not None:
        require(old == certified == truth)
        return "supported"
    return "lucky" if old == truth else "wrong"


def audit():
    groups = Counter()
    visible = {}
    different_truth = mixed_claims = 0
    for ref, now, truth in samples():
        pair = ref, now
        if pair not in visible:
            result = alternatives(ref, now)
            choices = [lab._leaders(growth(ref, now, v)) for v in result]
            require(len(choices) == len(set(choices)) and 1 <= len(choices) <= 2)
            decided = choices[0] if len(choices) == 1 else None
            rules = changes.compare(ref, now)
            require(rules["serial"] == decided)
            visible[pair] = (decided, rules["nondecreasing"], set())
        decided, old, hidden = visible[pair]
        hidden.add(truth)
        require(decided is None or decided == truth)
        groups[classify(old, decided, truth)] += 1
    subsets = Counter()
    for decided, old, hidden in visible.values():
        different_truth += len(hidden) > 1
        if decided is None and old is not None:
            subsets["old_claim_ambiguous"] += 1
            mixed_claims += old in hidden and len(hidden) > 1
        elif decided is None:
            subsets["still_ambiguous"] += 1
        else:
            subsets["supported" if old is not None else "newly_provable"] += 1
    return {
        "ordered": dict(groups),
        "distinct_inputs": len(visible),
        "distinct": dict(subsets),
        "different_planted_leads_same_input": different_truth,
        "same_claim_both_right_and_wrong": mixed_claims,
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
