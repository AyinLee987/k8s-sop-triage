"""Independent request enumeration for the arithmetic-median integer model."""

from collections import Counter, defaultdict
from itertools import combinations_with_replacement, product
from statistics import median

import pytest
from test_monitor_witness import _read

from triage.current_witness import solve


def inputs(n, s, k, times, m, *, h=0, f=0, c=0):
    common = {"requests": n, "slow": s, "orders": k}
    stats = {**common, "http_5xx": h, "failed": f, "card_refusals": c}
    ranks = {
        **common,
        "legacy_possible": f <= h,
        "checkout_p50_ms": m,
        **dict(zip(("p50_ms", "p90_ms", "p99_ms"), times)),
    }
    return stats, ranks


def at(histogram, index):
    for ms, size in sorted(histogram.items()):
        if index < size:
            return ms
        index -= size
    raise AssertionError("missing position")


def verify(case, expected):
    low, high = expected
    stats, ranks = case
    result = solve(*case)
    assert set(result) == {"minimum", "maximum"}
    for key, target in (("minimum", low), ("maximum", high)):
        witness = result[key]
        assert set(witness) == {"slow_orders", "buckets"}
        times, checkout = Counter(), Counter()
        seen = set()
        for bucket in witness["buckets"]:
            assert set(bucket) == {"checkout", "ms", "count"}
            order, ms, count = (bucket[k] for k in ("checkout", "ms", "count"))
            assert type(order) is bool
            assert type(ms) is int and ms >= 0 and type(count) is int and count >= 1
            assert (order, ms) not in seen
            seen.add((order, ms))
            times[ms] += count
            if order:
                checkout[ms] += count
        n, k = stats["requests"], stats["orders"]
        assert sum(times.values()) == n and sum(checkout.values()) == k
        assert sum(size for ms, size in times.items() if ms >= 180) == stats["slow"]
        assert (
            sum(size for ms, size in checkout.items() if ms >= 180) == target == witness["slow_orders"]
        )
        for q in (50, 90, 99):
            assert at(times, int(n * (q / 100))) == ranks[f"p{q}_ms"]
        if ranks["checkout_p50_ms"] is not None:
            assert (at(checkout, (k - 1) // 2) + at(checkout, k // 2)) / 2 == ranks["checkout_p50_ms"]
    return result


def test_exhaustive_integer_requests_prove_extremes_and_reject_impossible_centers():
    # P99 is the maximum in these populations, so every duration is <=181.
    # For medians >=179 the lower center is >=2*179-181=177. Clamping
    # unreported smaller values to 177 preserves every tested observation.
    kinds = list(product((False, True), range(177, 182)))
    for n in range(1, 8):
        expected = defaultdict(set)
        for rows in combinations_with_replacement(kinds, n):
            times = sorted(t for _, t in rows)
            orders = [t for order, t in rows if order]
            pct = tuple(times[int(n * q)] for q in (0.5, 0.9, 0.99))
            key = n, sum(t >= 180 for t in times), len(orders), pct
            actual = sum(t >= 180 for t in orders)
            expected[(*key, None)].add(actual)
            if orders and (m := median(orders)) >= 179:
                expected[(*key, m)].add(actual)
        for key in [x[:-1] for x in expected if x[-1] is None]:
            for m in (None, 179, 179.5, 180, 180.5, 181):
                choices = expected.get((*key, m))
                case = inputs(*key, m)
                if choices:
                    verify(case, (min(choices), max(choices)))
                else:
                    assert solve(*case) is None


@pytest.mark.parametrize(
    ("case", "extremes"),
    [
        (_read(2, 1, 2, (210, 210, 210), 110), (1, 1)),
        (_read(2, 1, 2, (180, 180, 180), 179.5), (1, 1)),
        (_read(2, 1, 2, (180, 180, 180), 90, f=1), (1, 1)),
        (_read(5, 3, 2, (200, 300, 300), 200, h=1, f=2, c=1), (1, 2)),
        (_read(100, 48, 10, (99, 220, 300), 100), (4, 5)),
        (_read(100, 48, 10, (99, 220, 300), 90), (0, 5)),
        (_read(100, 48, 10, (99, 220, 300)), (0, 10)),
        (_read(100, 48, 0, (99, 220, 300)), (0, 0)),
        # P99 is no longer the maximum. The only slow request can be the upper center.
        (_read(101, 1, 2, (10, 20, 30), 1000), (1, 1)),
        (_read(101, 2, 3, (10, 20, 200), 200), (2, 2)),
    ],
)
def test_visible_measurement_reader_including_fractional_order_median(case, extremes):
    assert all(case)
    verify(case, extremes)


def test_high_tail_limits_the_two_centers_without_allocating_a_billion_slots():
    # The upper center needs nearly fifty million following positions. It
    # cannot exceed p99 (300), so the lower center is >=200, also slow.
    result = verify(
        _read(999_999_999, 200_000_000, 100_000_000, (50, 250, 300), 250), (50_000_001, 100_000_000)
    )
    assert all(len(w["buckets"]) <= 16 for w in result.values())


@pytest.mark.parametrize(
    "case",
    [
        inputs(2, 1, 2, (180, 180, 180), 89.5),  # negative lower center
        inputs(2, 1, 2, (180, 180, 180), 180),  # an upper-median witness only
        inputs(2, 1, 2, (180, 180, 180), 90.25),
        inputs(2, 1, 1, (180, 180, 180), 179.5),
        inputs(2, 1, 0, (180, 180, 180), 0),
        inputs(2, 1, 0, (180, 180, 181), None),
        inputs(10, 0, 3, (10, 180, 180), 15),
        inputs(10, 2, 4, (90, 301, 300), 150),
        inputs(10, 2, 4, (90, 300, 300), 150, f=2, c=1),
        inputs(10, 2, 4, (90, 300, 300), 150, h=8, f=1),
        inputs(1, 1, 1, (180, 180, 180), float("nan")),
        inputs(1, 1, 1, (180, 180, 180), float("inf")),
        inputs(1, 1, 1, (180, 180, 180), True),
    ],
)
def test_no_integer_witness(case):
    assert solve(*case) is None


def test_disagreement_ambiguous_types_and_missing_fields_are_not_usable():
    stats, ranks = _read(3, 1, 2, (20, 200, 200), 110, h=1, f=1, c=1)
    for change in ({"orders": 1}, {"http_5xx": 0}, {"slow": True}, {"failed": True}):
        assert solve(stats | change, ranks) is None
    for change in ({"legacy_possible": False}, {"slow": True}, {"requests": 4}, {"p50_ms": 20.5}):
        assert solve(stats, ranks | change) is None
    assert solve(stats, {k: v for k, v in ranks.items() if k != "checkout_p50_ms"}) is None
    assert solve(None, ranks) is None and solve(stats, None) is None
