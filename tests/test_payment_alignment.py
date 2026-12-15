"""Enumerate all clock offsets and subsequences independently of the endpoint sweep."""

import random
from collections import defaultdict
from itertools import combinations, product

import pytest

from triage import payment_window as w


def oracle(orders, charges, tick):
    # Tiny times in [0,60] make enumeration cheaper than using a second sweep.
    seen = defaultdict(set)
    for d in range(-65, 66):
        pairs = []
        for a, (s, done) in enumerate(orders):
            for b, (i, p) in enumerate(charges):
                if any(s <= i + d + x <= p + d + y <= done for x, y in product(range(tick), repeat=2)):
                    pairs.append((a, b))
        if not pairs:
            continue
        for (a1, b1), (a2, b2) in combinations(pairs, 2):
            if a1 == a2 or b1 == b2:
                return None
        seen[tuple(pairs)].add(d)
    if not seen:
        return None
    top = max(map(len, seen))
    best = [edges for edges in seen if len(edges) == top]
    summary = {"peak": top, "ties": len(best)}
    if len(best) == 1:
        chosen = best[0]
        shifts = seen[chosen]
        summary.update(
            interval=(min(shifts), max(shifts)),
            pairs=list(chosen),
            with_other_pair=max((len(g) for g in seen if not set(chosen).issuperset(g)), default=0),
        )
    return summary


def test_all_offset_regions_match_brute_force(monkeypatch):
    monkeypatch.setattr(w, "TICK", 2)
    rng = random.Random(2123)
    results = set()
    for _ in range(130):
        start1 = sorted(rng.sample(range(54), 3))
        start2 = sorted(rng.sample(range(0, 54, 2), 3))
        orders = [
            (s, min(s + rng.randrange(1, 7), next_start - 1))
            for s, next_start in zip(start1, [*start1[1:], 60], strict=True)
        ]
        charges = [
            (s, min(s + 2 * rng.randrange(0, 2), next_start - 2))
            for s, next_start in zip(start2, [*start2[1:], 60], strict=True)
        ]
        value = w.align(orders, charges)
        assert value == oracle(orders, charges, 2)
        results.add("skip" if value is None else "unique" if value["ties"] == 1 else "ties")
    assert results == {"skip", "unique", "ties"}


def test_one_nanosecond_endpoint_is_a_real_overlap(monkeypatch):
    monkeypatch.setattr(w, "TICK", 2)
    assert w.align([(8, 9), (11, 13)], [(0, 2), (4, 6)]) == {
        "peak": 2,
        "ties": 1,
        "pairs": [(0, 0), (1, 1)],
        "interval": (7, 7),
        "with_other_pair": 1,
    }


@pytest.mark.parametrize("data", [[], None, [(3, 2)], [(True, 1)], [(0,)], [(0, -1)]])
def test_reject_invalid_interval(data):
    with pytest.raises(ValueError):
        w.align(data, [(0, 0)])
    with pytest.raises(ValueError):
        w.align([(0, 10)], data)


def test_decline_overlap_excessive_work_and_nonintegral_payment_ticks():
    with pytest.raises(ValueError):
        w.align([(0, 10)], [(1, 1)])
    assert w.align([(0, 1), (1, 3)], [(0, 0)]) is None
    assert w.align([(0, 0)], [(0, 0), (0, 0)]) is None
    assert w.align([(i, i) for i in range(16385)], [(0, 0)]) is None
