"""Necessary restrictions on a hypothetical one-for-one assignment to Locust rows.

This is a sensitivity check, not a request join. Durations are printed in ms.
All internal comparisons use integer microseconds, including half-ms buckets.
"""

from __future__ import annotations

from itertools import combinations
from math import comb

_SCALE = 1000


def _check(row):
    if any(type(row.get(k)) is not int for k in ("n", "failures", "avg", "min", "max", "med")):
        raise ValueError("expected printed Locust integers")
    if not (
        0 < row["failures"] < row["n"] <= 10**8
        and 0 <= row["min"] <= row["avg"] <= row["max"] <= 10**8
        and row["min"] <= row["med"] <= row["max"]
        and 0 < row["med"] < 100
    ):
        raise ValueError("unsupported row or median bucket")

    # First rule out contradictions within the client row itself. Assume
    # every call is timed. One reaches the maximum, one the minimum. At the
    # lower median position the bucket (possibly clamped) is below 100.
    n, low, high, med = row["n"], row["min"], row["max"], row["med"]
    middle = (n - 1) // 2
    least = (middle * low + high) * _SCALE + (n - middle - 1) * max(low * _SCALE, med * _SCALE - 500)
    # An actual maximum just short of med+1 could have clamped a higher bucket.
    most = (low + 1 + middle * (med + 1) + (n - middle - 1) * (high + 1)) * _SCALE
    if least >= (row["avg"] + 1) * n * _SCALE or most <= row["avg"] * n * _SCALE:
        raise ValueError("inconsistent client statistics")


def success_floor_us(row, *, median=True):
    """Lower bound on time spent on nonfailures, not a fit to their distribution."""
    _check(row)
    n, failed = row["n"], row["failures"]
    low = row["min"] * _SCALE
    floor = (n - failed) * low
    if median:
        # Position (n-1)//2 is the lower middle. Give every failure credit
        # for a high bucket, even if it could have been a short request.
        count = max(0, n - (n - 1) // 2 - failed)
        floor += count * max(0, row["med"] * _SCALE - 500 - low)
    return floor


def _caps(row):
    top = (row["avg"] + 1) * row["n"] * _SCALE
    return (
        (row["max"] + 1) * _SCALE,
        top - success_floor_us(row, median=False),
        top - success_floor_us(row),
        max(row["min"] * _SCALE, row["med"] * _SCALE - 500),
        (row["med"] + 1) * _SCALE,
        row["n"] // 2,
    )


def _level(bounds, caps):
    maximum, mean, median, success_high, above_bucket, allowance = caps
    high = max(bounds)
    if high >= maximum:
        return 0
    total = sum(bounds)
    # One of the successes or failures must reach the displayed maximum.
    # Its extra contribution is cheapest at the largest available floor.
    if total + max(0, maximum - _SCALE - high) >= mean:
        return 1
    if total + max(0, maximum - _SCALE - max(high, success_high)) >= median:
        return 2
    # At most half the sample can lie strictly above the lower median.
    if sum(v >= above_bucket for v in bounds) > allowance:
        return 2
    return 3


def assignments(observed, get, post, *, tolerance_us=0, redirect_us=0):
    """Partition line numbers. One lapse of an assumption can invalidate the entire projection.

    Give each client row an optional tolerance below the frontend duration.
    The optional redirect floor applies to the total additional time of each
    *individual* redirected failure, never to its population average.
    """
    get_caps, post_caps = _caps(get), _caps(post)
    if (
        not isinstance(observed, dict)
        or not 2 <= len(observed) <= 16
        or any(
            type(i) is not int or i < 1 or type(x) is not int or not 0 <= x <= 10**8
            for i, x in observed.items()
        )
        or get["failures"] + post["failures"] != len(observed)
        or any(type(x) is not int or not 0 <= x <= 10**9 for x in (tolerance_us, redirect_us))
    ):
        raise ValueError("expected a small, complete one-to-one hypothesis")
    floors = {k: v * _SCALE - tolerance_us for k, v in observed.items()}
    get_floor = {k: max(v, get["min"] * _SCALE) for k, v in floors.items()}
    post_floor = {k: max(v + redirect_us, post["min"] * _SCALE) for k, v in floors.items()}
    levels = [0] * 4
    candidates = []
    lines = sorted(observed)
    for subset in combinations(lines, post["failures"]):
        direct = [get_floor[i] for i in lines if i not in subset]
        redirected = [post_floor[i] for i in subset]
        result = min(_level(direct, get_caps), _level(redirected, post_caps))
        levels[result] += 1
        if result == 3:
            candidates.append(list(subset))
    return {
        "all": comb(len(lines), post["failures"]),
        "max_pass": sum(levels[1:]),
        "mean_pass": sum(levels[2:]),
        "median_pass": levels[3],
        "get_failure_cap_us": get_caps[2],
        "post_failure_cap_us": post_caps[2],
        "post_candidates": candidates,
    }
