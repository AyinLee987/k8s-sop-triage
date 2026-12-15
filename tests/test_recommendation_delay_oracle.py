"""Exhaustive integer-clock and partial-assignment checks on tiny synthetic pages."""

from itertools import product
from random import Random

from triage.recommendation_delay import bound

A, B, C, D, E, F = (c * 10 for c in "ABCDEF")
CART, ORDER = "view user cart", "order placed"
BASE = 1_700_000_000_000_000_000  # Adjacent nanoseconds cannot be distinguished as floats.


def oracle(front, rec, skew, threshold, budget):
    shifts = range(-skew, skew + 1)
    # Keep a request only if it is covered at every possible clock setting.
    fixed = [
        (entry, end, target)
        for start, entry, end, target in front
        if all(rec[0][0] + d <= start and end <= rec[-1][0] + d for d in shifts)
    ]
    width = min(5, len({sku for _, ids in rec for sku in ids}))
    answers = [set() for _ in range(budget + 1)]
    for choices in product(range(-1, len(rec)), repeat=len(fixed)):
        missing = choices.count(-1)
        used = {i for i in choices if i != -1}
        if missing > budget or len(used) + missing != len(fixed):
            continue
        for shift in shifts:
            slow = 0
            for (entry, end, target), i in zip(fixed, choices):
                if i == -1:
                    continue
                t, ids = rec[i]
                if not entry <= t + shift <= end or target in ids:
                    break
                if target == ORDER and len(ids) < width:
                    break
                slow += target not in (ORDER, CART) and end - (t + shift) >= threshold
            else:
                for k in range(missing, budget + 1):
                    answers[k].add(slow)
    return tuple(min(values, default=None) for values in answers)


def check(front, rec, skew, threshold, budget=3):
    requests = sorted((BASE + s, BASE + a, BASE + b, target) for s, a, b, target in front)
    logs = sorted((BASE + t, ids) for t, ids in rec)
    actual = bound(requests, logs, skew_ns=skew, threshold_ns=threshold, max_missing=budget)
    assert actual == oracle(requests, logs, skew, threshold, budget), (front, rec, skew, threshold)
    return actual


def test_closed_coverage_uses_start_not_entry_and_excludes_both_unstable_edges():
    rec = [(0, (A, B)), (4, (B,)), (10, (A, B))]
    exterior = [(1, 7, 8, B), (2, 7, 9, B)]
    assert check(exterior, rec, 2, 2) == (0, 0, 0, 0)
    assert check(exterior + [(2, 6, 8, A)], rec, 2, 2) == (1, 0, 0, 0)
    assert check([(2, 6, 8, A)], rec, 2, 3, 0) == (0,)


def test_offset_is_shared_and_an_interior_nanosecond_can_be_the_only_solution():
    rec = [(0, ()), (4, (B,)), (6, (A,)), (10, ())]
    # Both could match at their preferred offset, but those offsets are opposite.
    assert check([(2, 5, 5, A), (2, 5, 5, B)], rec, 2, 1) == (None, 0, 0, 0)
    # The only joint solution is +1 ns. A's delay is exactly one nanosecond.
    assert check([(2, 5, 6, A), (2, 5, 7, B)], rec, 2, 1) == (1, 0, 0, 0)


def test_cart_consumes_capacity_but_does_not_add_to_the_delay_count():
    front = [(1, 2, 8, target) for target in (A, B, CART)]
    rec = [(0, ()), (2, (C,)), (5, (C,)), (7, (C,)), (10, ())]
    assert check(front, rec, 0, 2) == (1, 0, 0, 0)
    assert check(front, rec[1:], 0, 2) == (0, 0, 0, 0)  # All three start outside this page.
    assert check(front, rec[:1] + rec[2:], 0, 2) == (None, 0, 0, 0)


def test_distinct_lists_at_the_same_instant_and_zero_threshold():
    front = [(1, 5, 5, target) for target in (A, B, A)]
    rec = [(0, ()), (5, (A,)), (5, (B,)), (10, ())]
    assert check(front, rec, 0, 0) == (None, 2, 1, 0)


def test_order_width_uses_the_whole_page_and_caps_at_five():
    front = [(2, 3, 6, A), (2, 3, 6, ORDER)]
    rec = [(3, (B,)), (6, (B, C)), (10, (B,))]
    assert check(front, [(0, (C,)), *rec], 0, 3) == (1, 0, 0, 0)
    assert check(front, [(0, (C, D)), *rec], 0, 3) == (None, 0, 0, 0)
    assert check(front, [(0, (A,)), (3, (B,)), (6, (B, C, D, E, F))], 0, 3) == (1, 0, 0, 0)


def test_small_random_assignments():
    rng = Random(20261216)
    for _ in range(40):
        front = [
            (*sorted(rng.choices(range(2, 11), k=3)), rng.choice((A, B, C, CART, ORDER)))
            for _ in range(rng.randint(3, 4))
        ]
        rec = [(0, ()), (12, ())]
        for t in rng.sample(range(2, 11), 3):
            rec.append((t, tuple(rng.sample((A, B, C), rng.randrange(4)))))
        check(front, rec, rng.randrange(3), rng.randint(1, 5), budget=5)
