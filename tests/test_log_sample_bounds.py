"""Exhaust known subsets of synthetic samples without using the inference implementation."""

from itertools import combinations, combinations_with_replacement, product
from math import nextafter
from statistics import median

import pytest

from experiments.log_sample.bounds import infer


def stats(n, s, k, m=None, **extra):
    return {"requests": n, "slow_180ms": s, "checkout_attempts": k, "checkout_p50_ms": m, **extra}


def observe(rows):
    elapsed = sorted(float(t) for _, t in rows)
    orders = [float(t) for order, t in rows if order]
    n = len(rows)
    return stats(
        n,
        sum(t >= 180 for t in elapsed),
        len(orders),
        median(orders) if orders else None,
        **{f"p{q}_ms": round(elapsed[int(n * (q / 100))]) if n else None for q in (50, 90, 99)},
    )


def result(low, high, decision):
    return {"low": low, "high": high, "decision": decision}


def test_all_known_subsets_of_all_small_multisets_never_exclude_true_counts():
    kinds = list(product((False, True), (179.5, 180, 181)))
    for n in range(6):
        for rows in combinations_with_replacement(kinds, n):
            observed = observe(rows)
            actual = sum(order and ms >= 180 for order, ms in rows)
            expected = (
                "unknown"
                if not observed["slow_180ms"]
                else "yes"
                if actual == observed["slow_180ms"]
                else "no"
            )
            for size in range(n + 1):
                for subset in set(combinations(rows, size)):
                    answer = infer(observed, list(reversed(subset)))
                    assert answer is not None, (observed, subset)
                    assert (
                        0
                        <= answer["low"]
                        <= actual
                        <= answer["high"]
                        <= min(observed["slow_180ms"], observed["checkout_attempts"])
                    )
                    assert answer["decision"] in ("unknown", expected)
                    if size == n:
                        assert answer == result(actual, actual, expected)


@pytest.mark.parametrize(
    ("matched", "expected"),
    [
        ([], result(0, 4, "unknown")),
        ([(True, 180)], result(1, 4, "unknown")),
        ([(True, 179)], result(0, 3, "no")),
        ([(False, 180)], result(0, 3, "no")),
        ([(False, 179)], result(1, 4, "unknown")),
        ([(False, 179)] * 4, result(4, 4, "yes")),
        ([(True, 180)] * 4, result(4, 4, "yes")),
    ],
)
def test_each_confirmed_cell_constrains_counts_without_deduping_equal_values(matched, expected):
    assert infer(stats(8, 4, 4), matched) == expected


def test_information_that_does_not_distinguish_two_populations_must_abstain():
    shared = [(False, 50), (True, 250), (True, 300), (False, 70)]
    a = shared + [(True, 200), (False, 100)]
    b = shared + [(False, 200), (True, 100)]
    assert observe(a) == observe(b)
    assert infer(observe(a), shared) == result(2, 3, "unknown")
    assert infer(observe(a), a[:-1]) == result(3, 3, "yes")
    assert infer(observe(b), b[:-1]) == result(2, 2, "no")


def test_center_equals_threshold_does_not_make_both_even_centers_slow():
    assert infer(stats(4, 2, 2, 180), []) == result(1, 2, "unknown")
    assert infer(stats(4, 2, 2, 180), [(True, 179)]) == result(1, 1, "no")
    assert infer(stats(4, 2, 2, 180), [(True, 180)]) == result(1, 2, "unknown")
    assert infer(stats(4, 1, 2, 90), []) == result(0, 1, "unknown")
    assert infer(stats(4, 1, 2, 89.999), []) == result(0, 0, "no")
    assert infer(stats(4, 2, 3, 180), []) == result(2, 2, "yes")


def test_float_neighbors_and_global_half_even_rounding():
    small = nextafter(180.0, 0)
    rows = [(True, small), (True, 180), (False, 180.5), (False, 179.5)]
    values = observe(rows)
    assert values["checkout_p50_ms"] == values["p50_ms"] == values["p99_ms"] == 180
    assert infer(values, []) == result(1, 2, "unknown")
    assert infer(values, rows) == result(1, 1, "no")
    for ms in [178.5, 179.5, small, 180, 180.5, 181.5]:
        one = [(True, ms)]
        assert infer(observe(one), one) is not None
        assert infer(observe(one) | {"p90_ms": 179 if ms < 180 else 181}, one) is None


def test_global_ranks_can_constrain_the_arithmetic_median_without_a_complete_trace():
    # With three fast requests p50 is their maximum and p99 the sole slow one.
    assert infer(stats(4, 1, 2, 110), []) == result(0, 1, "unknown")
    assert infer(stats(4, 1, 2, 110, p50_ms=100, p99_ms=200), []) == result(1, 1, "yes")
    assert infer(stats(4, 1, 2, 100, p50_ms=120, p99_ms=250), []) == result(0, 0, "no")
    assert infer(stats(4, 1, 2, 110, p50_ms=100, p99_ms=200), [(False, 200)]) is None


def test_absent_median_does_not_imply_a_fast_checkout_or_an_empty_sample():
    assert infer({"requests": 2, "slow_180ms": 1, "checkout_attempts": 1}, []) == result(0, 1, "unknown")
    assert infer(stats(3, 0, 2, 120), []) == result(0, 0, "unknown")
    assert infer(stats(0, 0, 0), []) == result(0, 0, "unknown")
    assert infer(stats(3, 1, 0), []) == result(0, 0, "no")


def test_median_in_a_gap_cannot_be_promoted_to_a_binary_conclusion():
    # Two slow slots at or below 200.5, then a third at or above 249.5.
    # A single 220 or a pair averaging 207 cannot occupy these slots.
    assert infer(stats(3, 3, 1, 220, p50_ms=200, p99_ms=250), []) is None
    assert infer(stats(3, 3, 2, 207, p50_ms=200, p99_ms=250), []) is None
    assert infer(stats(3, 3, 2, 220, p50_ms=200, p99_ms=250), []) == result(2, 2, "no")
    # An observed center at 180 would require a partner at 220, in the gap.
    assert infer(stats(4, 3, 2, 200, p50_ms=200, p99_ms=250), [(True, 180)]) is None


@pytest.mark.parametrize(
    ("observed", "matched"),
    [
        (stats(3, 1, 1), [(True, 180), (False, 200)]),
        (stats(3, 1, 1), [(True, 180), (True, 100)]),
        (stats(2, 1, 1, 181), [(True, 180)]),
        (stats(2, 1, 2, 181), [(True, 100), (True, 260)]),
        (stats(1, 1, 1, 200, p50_ms=180), []),
        (stats(1, 1, 1, p90_ms=200, p99_ms=201), []),
        (stats(0, 0, 0, p50_ms=0), []),
        (stats(0, 0, 0), [(False, 1)]),
        (stats(5, 0, 1, p90_ms=181), []),
        (stats(2, 1, 0, 100), []),
        (stats(2, 1, 1, observation_error="unavailable"), []),
        (stats(2, 1, 1, invalid_requests=2), []),
        (stats(1, True, 1), []),
        (stats(1, 0, 1, False), []),
        (stats(2, 1, 3), []),
        (stats(2, -1, 1), []),
        (stats(2, 1, 1, p50_ms=180.1), []),
        (stats(2, 1, 1), [(1, 180)]),
        (stats(2, 1, 1), [(True, -1)]),
        (stats(2, 1, 1), [(True, float("nan"))]),
        (stats(2, 1, 1), [(False, float("inf"))]),
        (stats(2, 1, 1), [(True, "180")]),
        (stats(2, 1, 1), [(False, True)]),
        (stats(2, 1, 1), [None]),
        (None, []),
        ({}, []),
    ],
)
def test_contradictions_or_malformed_inputs_are_not_proofs(observed, matched):
    assert infer(observed, matched) is None


def test_large_missing_population_stays_compressed():
    assert infer(stats(10**9, 500_000_000, 500_000_000, 180), []) == result(
        250_000_000, 500_000_000, "unknown"
    )
