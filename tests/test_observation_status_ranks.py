"""Check the relationship between errors, checkout latency and the slow suffix."""

from itertools import combinations, product

import pytest
from test_observation_integrity import completed, observe, refused
from test_observation_ranks import _accepted

from triage import matched_bounds, observation_stats, remediate

_SIZES = (50, 60, 75, 99, 100)
_FAST = ((30, 170), (12.5, 75), (179.5, 179.75))
_PEAKS = (400, 500.5, 901, 1250)


def _card_pair(n, fast, peak):
    before = observe(completed("bad", 500), home=n - 1)
    after = observe(
        completed("ok", ms=fast[0]),
        completed("declined", 500, fast[1]),
        refused("declined"),
        completed("page", ms=peak, path="/"),
        home=n - 3,
    )
    return before, after, dict(after, slow_non_error=0)


@pytest.mark.parametrize(("n", "fast", "peak"), list(product(_SIZES, _FAST, _PEAKS)))
def test_slow_request_cannot_be_the_declined_order_if_that_breaks_the_checkout_median(n, fast, peak):
    before, after, changed = _card_pair(n, fast, peak)
    assert after["resolved"] and after["slow_180ms"] == after["slow_non_error"] == 1
    assert after["p99_ms"] == round(peak)
    assert all(_accepted(before, after).values())
    assert not any(_accepted(before, changed).values())


def test_the_declined_order_can_really_be_slow():
    row = observe(completed("ok", ms=12), completed("card", 500, 210), refused("card"), home=48)
    assert row["resolved"] and row["slow_non_error"] == 0
    assert remediate.reliable_observation(row)


@pytest.mark.parametrize("failed_order", [True, False])
def test_odd_checkout_median_identifies_the_only_slow_request(failed_order):
    row = observe(
        completed("order", 500 if failed_order else 200, ms=200),
        completed("page", 200 if failed_order else 500, path="/"),
        home=0,
    )
    assert remediate.reliable_observation(row)
    assert not remediate.reliable_observation(dict(row, slow_non_error=int(failed_order)))


def _placements(n, k, fast, low, high):
    # Singleton bands expose each global slot separately for the oracle.
    bands = [(1, i, i) for i in range(n)]

    def slots(rank):
        return [
            i for i, j, _, _ in matched_bounds._order_centers(bands, n, k, rank, fast, (low, high)) if i == j
        ]

    right = slots(k // 2)
    if k % 2:
        return {(i, i) for i in right}
    return {(i, j) for i in slots(k // 2 - 1) for j in right if i < j}


def _compare_slots(limit):
    comparisons = 0
    for n in range(1, limit + 1):
        for k in range(1, n + 1):
            for fast in range(n + 1):
                attainable = {}
                for slots in combinations(range(n), k):
                    count = sum(i >= fast for i in slots)
                    attainable.setdefault(count, set()).add((slots[(k - 1) // 2], slots[k // 2]))
                for low in attainable:
                    expected = set()
                    for high in range(low, max(attainable) + 1):
                        expected.update(attainable[high])
                        assert _placements(n, k, fast, low, high) == expected
                        comparisons += 1
    return comparisons


def test_center_restrictions_match_every_checkout_subset_through_twelve_rows():
    assert _compare_slots(12) == 3521


def test_status_bounds_match_every_distinct_slow_subset_through_seven_rows():
    for n in range(1, 8):
        for k in range(n + 1):
            for failed, other in product(range(k + 1), range(n - k + 1)):
                errors = {*range(failed), *range(k, k + other)}
                observed = {}
                for size in range(n + 1):
                    for subset in combinations(range(n), size):
                        healthy = sum(i not in errors for i in subset)
                        count = sum(i < k for i in subset)
                        observed.setdefault((size, healthy), set()).add(count)
                for (size, healthy), counts in observed.items():
                    row = {
                        "requests": n,
                        "checkout_attempts": k,
                        "checkout_failed": failed,
                        "checkout_5xx": failed,
                        "http_500": failed + other,
                        "other_4xx": 0,
                        "slow_180ms": size,
                        "slow_non_error": healthy,
                    }
                    low, high = observation_stats._slow_order_bounds(row)
                    assert set(range(low, high + 1)) == counts
