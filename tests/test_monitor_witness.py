"""Check compressed counterexamples against independently enumerated requests."""

from collections import Counter, defaultdict
from itertools import combinations_with_replacement, product
from statistics import median

import pytest

from triage import population_ranks, symptom_scope
from triage.monitor_witness import solve
from triage.remediate import describe


def _read(n, s, k, percentiles, m=None, *, h=0, f=0, c=0):
    p50, p90, p99 = percentiles
    summary = describe(
        {
            "seconds": 165,
            "requests": n,
            "slow_180ms": s,
            "share_slow": round(s / n, 3),
            "p50_ms": p50,
            "p90_ms": p90,
            "p99_ms": p99,
            "checkout_p50_ms": m,
            "checkout_attempts": k,
            "checkout_failed": f,
            "http_500": h,
            "card_rejected": c,
        },
        checkout=True,
    )
    line = symptom_scope.MARKER + summary
    record = {"messages": [{"role": "user", "content": line}]}
    return symptom_scope.monitor(record), population_ranks.read(record)


def _pick(counts, rank):
    for t, count in sorted(counts.items()):
        rank -= count
        if rank < 0:
            return t
    raise AssertionError("missing rank")


def _verify(inputs, expected):
    stats, ranks = inputs
    result = solve(stats, ranks)
    assert set(result) == {"minimum", "maximum"}
    global_times = []
    for side, value in zip(("minimum", "maximum"), expected):
        witness = result[side]
        times, orders = Counter(), Counter()
        keys = set()
        for bucket in witness["buckets"]:
            assert set(bucket) == {"checkout", "ms", "count"}
            checkout, ms, count = (bucket[k] for k in ("checkout", "ms", "count"))
            assert type(ms) is int and ms >= 0 and type(count) is int and count > 0
            assert type(checkout) is bool and (checkout, ms) not in keys
            keys.add((checkout, ms))
            times[ms] += count
            if checkout:
                orders[ms] += count
        n, k = stats["requests"], stats["orders"]
        assert sum(times.values()) == n and sum(orders.values()) == k
        assert sum(v for t, v in times.items() if t >= 180) == stats["slow"]
        assert (
            sum(v for t, v in orders.items() if t >= 180)
            == value
            == witness["slow_orders"]
        )
        for q in (50, 90, 99):
            assert _pick(times, int(n * (q / 100))) == ranks[f"p{q}_ms"]
        if ranks["checkout_p50_ms"] is not None:
            assert _pick(orders, k // 2) == ranks["checkout_p50_ms"]
        global_times.append(times)
    assert global_times[0] == global_times[1]


def test_exact_integer_extremes_against_all_small_anonymous_multisets():
    # A consecutive alphabet also contains every integral arithmetic median
    # and both threshold fillers. Enumerate each route/time pairing, with
    # either checkout p50 convention and also with that field hidden.
    kinds = list(product((True, False), (178, 179, 180, 181)))
    for n in range(1, 8):
        possible = defaultdict(set)
        current = set()
        for rows in combinations_with_replacement(kinds, n):
            times = sorted(t for _, t in rows)
            orders = sorted(t for order, t in rows if order)
            s = sum(t >= 180 for t in times)
            slow_orders = sum(t >= 180 for t in orders)
            percentiles = tuple(times[int(n * q)] for q in (0.5, 0.9, 0.99))
            k = len(orders)
            possible[s, k, percentiles, None].add(slow_orders)
            if k:
                possible[s, k, percentiles, orders[k // 2]].add(slow_orders)
                current.add((s, k, percentiles, median(orders)))
        for key, choices in possible.items():
            _verify(_read(n, *key), (min(choices), max(choices)))
        for key in current - possible.keys():
            inputs = _read(n, *key)
            assert all(inputs)
            assert solve(*inputs) is None


def test_global_anchors_limit_both_sides_of_checkout_center():
    # Only position 51 (zero-based) remains between the global p50 and slow cut.
    _verify(_read(100, 48, 10, (99, 220, 300), 100), (4, 4))
    # The upper median must be at positions 45..49, before the global p50.
    _verify(_read(100, 55, 20, (182, 220, 300), 181, h=9, f=5, c=3), (10, 14))


def test_large_counts_with_an_even_checkout_sample_stay_compressed():
    inputs = _read(999_999_999, 200_000_000, 100_000_000, (50, 250, 300), 250)
    _verify(inputs, (50_000_000, 100_000_000))


@pytest.mark.parametrize(
    "inputs",
    [
        _read(2, 1, 2, (210, 210, 210), 110),  # newer arithmetic median of 10 and 210
        _read(2, 1, 2, (180, 180, 180), 179.5),
        _read(10, 0, 0, (10, 180, 180)),  # 179.8 would round to 180
        _read(2, 0, 1, (5, 5, 5), 5, f=1),  # failure without 5xx
    ],
)
def test_no_integer_legacy_witness_does_not_disprove_current_measurement(inputs):
    assert all(inputs)
    assert solve(*inputs) is None


def test_abstain_on_mixed_or_damaged_summaries():
    stats, ranks = _read(3, 1, 2, (20, 200, 200), 200, h=1, f=1, c=1)
    for change in (
        {"orders": 1},
        {"http_5xx": 0},
        {"http_5xx": 3},
        {"card_refusals": 2},
        {"failed": True},
    ):
        assert solve(stats | change, ranks) is None
    for change in (
        {"p99_ms": 201},
        {"p50_ms": 30.5},
        {"checkout_p50_ms": float("nan")},
        {"slow": True},
    ):
        assert solve(stats, ranks | change) is None
    assert solve(None, ranks) is None and solve(stats, None) is None
