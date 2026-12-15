"""Reference enumeration for removing a known checkout from historical integer ranks."""

from collections import Counter, defaultdict
from itertools import combinations_with_replacement

import pytest

from triage import rank_removal

FIELDS = ("p50_ms", "p90_ms", "p99_ms", "checkout_p50_ms")


def _ranks(orders, other):
    times = sorted(orders + other)
    ranks = tuple(times[int(len(times) * q)] for q in (0.5, 0.9, 0.99))
    return (*ranks, orders[len(orders) // 2] if orders else None)


def _oracle(n, k, values, removed, pins):
    """Enumerate both routes independently. Keep impossible membership cases too."""
    required = Counter((removed, *pins))
    cases = defaultdict(set)
    for orders in combinations_with_replacement(values, k):
        contains = required <= Counter(orders)
        if contains:
            remaining = list(orders)
            remaining.remove(removed)
        for other in combinations_with_replacement(values, n - k):
            slow = sum(ms >= 180 for ms in orders + other)
            results = cases[(slow, *_ranks(orders, other))]
            if contains:
                results.add(_ranks(tuple(remaining), other))
    return cases


def _replay(stats, removed, pins, cap, field, value):
    buckets = rank_removal.witness(stats, removed, field, value, extra_orders=pins, cap=cap)
    if buckets is None:
        return None
    orders, other = [], []
    for ms, k, b in buckets:
        assert all(type(i) is int for i in (ms, k, b))
        assert 0 <= ms <= cap and k >= 0 and b >= 0 and 0 < k + b <= stats["requests"]
        orders.extend([ms] * k)
        other.extend([ms] * b)
    orders.sort()
    assert len(orders) == stats["orders"]
    assert len(orders) + len(other) == stats["requests"]
    assert sum(ms >= 180 for ms in orders + other) == stats["slow"]
    assert _ranks(orders, other) == tuple(stats[key] for key in FIELDS)
    orders.remove(removed)
    assert Counter(pins) <= Counter(orders)
    result = _ranks(orders, other)
    assert result[FIELDS.index(field)] == value
    return result


def _check(n, k, values, removed, pins=()):
    for (slow, *before), possible in _oracle(n, k, values, removed, pins).items():
        stats = {"requests": n, "orders": k, "slow": slow, **dict(zip(FIELDS, before, strict=True))}
        got = rank_removal.solve(stats, removed, extra_orders=pins, cap=values[-1])
        context = (stats, removed, pins, values)
        if not possible:
            assert got is None, context
            continue
        assert got is not None, context
        for key, column in zip(FIELDS, zip(*possible, strict=True), strict=True):
            expected = [None, None] if column[0] is None else [min(column), max(column)]
            assert got[key] == expected, (key, *context)
            # Test actual membership on the grid, including unattainable
            # targets. A different population can realize each endpoint.
            for value in values:
                after = _replay(stats, removed, pins, values[-1], key, value)
                assert (after is not None) == (value in column), (key, value, *context)


@pytest.mark.parametrize(
    "n,k,cap", [(2, 1, 3), (3, 2, 2), (4, 4, 2), (5, 3, 2), (11, 6, 1), (12, 5, 1), (101, 2, 1)]
)
def test_every_small_integer_population_and_removal(n, k, cap):
    for removed in range(cap + 1):
        _check(n, k, range(cap + 1), removed)


@pytest.mark.parametrize(
    "n,k,removed,pins",
    [
        (4, 2, 179, ()),
        (4, 2, 180, ()),
        (5, 3, 179, (180,)),
        (5, 4, 180, (180, 180)),
        (11, 5, 181, (0, 180)),
        (12, 4, 179, (180, 181)),
    ],
)
def test_slow_boundary_and_distinct_copies_of_pinned_orders(n, k, removed, pins):
    # For these summaries all fixed values belong to this grid. Rounding
    # 1..178 down to 0 or up to 179 preserves all old ranks, pins and slow
    # counts. Both maps are monotone, so post-removal extrema occur on-grid.
    _check(n, k, (0, 179, 180, 181), removed, pins)


@pytest.mark.parametrize(
    "cap,slow,expected",
    [
        (7, 0, [0, 7]),
        (181, 0, [0, 179]),
        (180, 1, [180, 180]),
        (60000, 1, [180, 60000]),
    ],
)
def test_removing_the_only_checkout_can_expose_an_unreported_maximum(cap, slow, expected):
    # At 101 requests P99 is only the second-largest. At 100 it is the maximum.
    stats = {"requests": 101, "orders": 1, "slow": slow, **dict.fromkeys(FIELDS, 0)}
    got = rank_removal.solve(stats, 0, cap=cap)
    assert got["p99_ms"] == expected
    assert got["p50_ms"] == got["p90_ms"] == [0, 0]
    assert got["checkout_p50_ms"] == [None, None]
    for value in set(expected):
        assert _replay(stats, 0, (), cap, "p99_ms", value) == (0, 0, value, None)
