"""Independent finite witnesses for the three monitor bounds. No incident data."""

from functools import lru_cache
from itertools import combinations_with_replacement, product
from statistics import median

import pytest

from triage.remediate import describe
from triage.symptom_scope import MARKER, markdown, monitor


def measure(n, s, k, f, h, c, order_median, times=None):
    values = sorted(times or [10] * (n - s) + [210] * s)
    text = describe({
        "seconds": 60,
        "requests": n,
        "slow_180ms": s,
        "share_slow": round(s / n, 3),
        "p50_ms": round(values[n // 2]),
        "p90_ms": round(values[int(n * .90)]),
        "p99_ms": round(values[int(n * .99)]),
        "checkout_p50_ms": order_median,
        "checkout_attempts": k,
        "checkout_failed": f,
        "http_500": h,
        "card_rejected": c,
    }, checkout=True)
    return monitor({"messages": [{"role": "user", "content": MARKER + text}]})


def minima(stats):
    return (stats["slow_outside_checkout_min"], stats["slow_without_http_5xx_min"],
            stats["slow_checkout_not_failed_min"])


def test_request_capacity_alone_can_force_slow_nonfailed_orders():
    for m in (None, 180, 210):
        stats = measure(4, 4, 4, 1, 1, 0, m, [m or 210] * 4)
        assert minima(stats) == (0, 3, 3)
        if m is None:
            assert "根据下单中位耗时" not in markdown({"measurement": stats, "separate": []})


def test_slow_requests_and_server_errors_can_be_forced_onto_different_routes():
    # Only one checkout failure can be a 5xx. At least two orders were slow.
    assert minima(measure(8, 2, 4, 1, 3, 0, 210)) == (0, 1, 1)
    # Both 5xx were card refusals, but the two checkouts were fast.
    assert minima(measure(5, 3, 2, 2, 2, 2, 10)) == (3, 3, 0)
    # Those same failures could instead be 4xx, leaving both 5xx outside checkout.
    assert minima(measure(5, 3, 2, 2, 2, 0, 10)) == (3, 1, 0)


def test_even_median_and_rounding_boundaries():
    # Two central values of 0 and 180 still average 90. Below that, both must be fast.
    assert measure(4, 2, 4, 0, 0, 0, 89.999) is None
    assert minima(measure(4, 2, 4, 0, 0, 0, 90, [0, 0, 180, 180])) == (0, 2, 2)
    assert measure(4, 1, 4, 0, 0, 0, 180.001) is None
    # A rounded 180 is compatible with every checkout taking just under the threshold.
    assert minima(measure(4, 0, 4, 0, 0, 0, 180, [179.75] * 4)) == (0, 0, 0)


@lru_cache(maxsize=None)
def order_times(k, slow):
    """Enumerate actual durations giving the requested count under either median rule."""
    witnesses = {}
    for values in combinations_with_replacement([0, 89, 90, 178, 179, 179.75, 180, 181], k):
        if sum(v >= 180 for v in values) != slow:
            continue
        witnesses[None] = values
        if k:
            for visible in (round(values[k // 2]), median(values)):
                if visible in (0, 89, 90, 179, 180, 181):
                    witnesses[visible] = values
    return witnesses


@pytest.mark.parametrize("n", range(1, 6))
def test_each_bound_equals_the_smallest_witness_for_the_same_counts_and_checkout_median(n):
    # Columns are checkout, failed checkout, 5xx, card refusal. Include 4xx
    # checkout failures and non-checkout 5xx independently of all durations.
    categories = [
        (0, 0, 0, 0), (0, 0, 1, 0), (1, 0, 0, 0),
        (1, 1, 0, 0), (1, 1, 1, 0), (1, 1, 1, 1),
    ]
    choices = list(product(categories, (False, True)))
    best, times = {}, {}
    for rows in combinations_with_replacement(choices, n):
        k, f, h, c = map(sum, zip(*(flags for flags, _ in rows)))
        s = sum(slow for _, slow in rows)
        slow_orders = sum(slow and flags[0] for flags, slow in rows)
        actual = (
            sum(slow and not checkout for (checkout, _, _, _), slow in rows),
            sum(slow and not server_error for (_, _, server_error, _), slow in rows),
            sum(slow and checkout and not failed for (checkout, failed, _, _), slow in rows),
        )
        other = tuple(210 if slow else 10 for flags, slow in rows if not flags[0])
        for m, values in order_times(k, slow_orders).items():
            summary = (n, s, k, f, h, c, m)
            times[summary] = values + other
            best[summary] = tuple(map(min, best.get(summary, actual), actual))
    assert best
    for summary, expected in best.items():
        stats = measure(*summary, times=times[summary])
        assert stats is not None and minima(stats) == expected, summary
