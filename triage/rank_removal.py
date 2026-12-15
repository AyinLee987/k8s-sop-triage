"""Exact sensitivity of historical latency ranks to deleting one named checkout.

All times are nonnegative integer milliseconds. The old summary reports
order statistics, including the *upper* checkout median. Reweighting the same
requests after deleting one is a descriptive calculation, not a causal model.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter

from triage.population_ranks import _positions

GLOBAL = ("p50_ms", "p90_ms", "p99_ms")
CHECKOUT = "checkout_p50_ms"
METRICS = (*GLOBAL, CHECKOUT)


def _problem(stats, removed_ms, extra_orders, cap):
    if type(cap) is not int or not 0 <= cap < 2**52 or not isinstance(stats, dict):
        return None
    if stats.get("legacy_possible", True) is not True or stats.get("current_template", False) is not False:
        return None
    n, k, s = (stats.get(key) for key in ("requests", "orders", "slow"))
    if (
        any(type(v) is not int for v in (n, k, s))
        or not (1 <= k <= n < 2**52 and 0 <= s <= n)
        or not isinstance(extra_orders, (list, tuple))
        or len(extra_orders) >= k
    ):
        return None
    pins = (removed_ms, *extra_orders)
    if any(type(x) is not int or not 0 <= x <= cap for x in pins):
        return None
    times = [stats.get(key) for key in METRICS]
    if any(type(x) not in (int, float) or not 0 <= x <= cap or int(x) != x for x in times):
        return None

    # (latest included duration, orders-only, lower and upper prefix counts).
    # A rank r with value v needs <=r observations below v and >=r+1 through v.
    anchors = [(179, False, n - s, n - s), (cap, False, n, n), (cap, True, k, k)]
    for i, (rank, value) in enumerate(zip([*_positions(n), k // 2], times, strict=True)):
        anchors.extend(((int(value) - 1, i == 3, 0, rank), (int(value), i == 3, rank + 1, n)))
    return n, k, Counter(pins), anchors


def _fit(problem, extra=()):
    """An exact prefix feasibility test with optional construction of a small witness.

    At each time keep intervals for checkout, other, and their sum. With
    unrestricted additional observations, any larger pair is reachable iff
    it meets the minima for all three. A mandatory checkout at this time
    increments the order and sum minima before intersecting new bounds.
    """
    n, k, pins, anchors = problem
    cuts = sorted({*pins, *(a[0] for a in anchors), *(a[0] for a in extra)})
    # order lower/upper, total lower/upper
    limits = {t: [0, k, 0, n] for t in cuts}
    for t, order, lo, hi in (*anchors, *extra):
        i = 0 if order else 2
        limits[t][i] = max(limits[t][i], lo)
        limits[t][i + 1] = min(limits[t][i + 1], hi)
    orders = others = total = 0
    trail = []
    for t in cuts:
        low, high, least, most = limits[t]
        if t < 0:
            if low or least:
                return None
            continue
        low = max(low, orders + pins[t])
        total = max(least, total + pins[t], low + others)
        if low > high or total > min(most, high + n - k):
            return None
        orders = max(low, total - (n - k))
        others = max(others, total - high)
        trail.append((t, orders, others, total))

    # Work backwards, choosing the smallest feasible earlier population.
    # An assigned increment at t can always be placed at t itself.
    out = []
    end_o, end_b = k, n - k
    for i in range(len(trail) - 1, -1, -1):
        t = trail[i][0]
        _, lo, lb, size = trail[i - 1] if i else (0, 0, 0, 0)
        before_o = max(lo, size - end_b)
        before_b = size - before_o
        if before_b < lb or end_o - before_o < pins[t] or before_b > end_b:
            raise ValueError("unreachable prefix")
        if before_o + before_b < end_o + end_b:
            out.append((t, end_o - before_o, end_b - before_b))
        end_o, end_b = before_o, before_b
    return out[::-1]


def _after(problem, removed_ms, key, value, *, minimum):
    n, k, _, _ = problem
    order = key == CHECKOUT
    rank = (k - 1) // 2 if order else _positions(n - 1)[GLOBAL.index(key)]
    t = value if minimum else value - 1
    count = rank + int(removed_ms <= t)
    # Remaining rank <= value iff the original prefix through value has
    # room for it and, when applicable, the deleted request. For >= value
    # impose the opposite bound on the prefix strictly below value.
    return (t, order, count + 1, n) if minimum else (t, order, 0, count)


def solve(stats, removed_ms, *, extra_orders=(), cap=60000):
    """Extrema for integer observations up to cap. Endpoints need not coincide."""
    problem = _problem(stats, removed_ms, extra_orders, cap)
    if problem is None or _fit(problem) is None:
        return None
    result = {}
    for key in METRICS:
        if (problem[1] if key == CHECKOUT else problem[0]) == 1:
            result[key] = [None, None]
            continue

        def possible(value, *, metric=key, minimum=True):
            test = _after(problem, removed_ms, metric, value, minimum=minimum)
            return _fit(problem, [test]) is not None

        low = bisect_left(range(cap + 1), True, key=possible)

        def impossible(value, fn=possible):
            return not fn(value, minimum=False)

        high = bisect_left(range(cap + 1), True, key=impossible) - 1
        if not 0 <= low <= high <= cap:
            raise ValueError("invalid deletion bounds")
        result[key] = [low, high]
    return result


def witness(stats, removed_ms, metric, value, *, extra_orders=(), cap=60000):
    """Return compressed original observations realizing one requested post-deletion value."""
    problem = _problem(stats, removed_ms, extra_orders, cap)
    if (
        problem is None
        or metric not in METRICS
        or type(value) is not int
        or not 0 <= value <= cap
        or (problem[1] if metric == CHECKOUT else problem[0]) <= 1
    ):
        return None
    limits = [_after(problem, removed_ms, metric, value, minimum=m) for m in (True, False)]
    return _fit(problem, limits)
