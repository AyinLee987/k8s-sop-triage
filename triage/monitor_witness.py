"""Construct integer-duration witnesses for the historical upper-median monitor."""

from collections import Counter
from itertools import pairwise

from triage.population_ranks import _positions


def _witness(n, levels, ranges):
    """Keep only changes of latency or route. All ranges are half open."""
    cuts = sorted({n, *levels, *(i for span in ranges for i in span)})
    buckets = Counter()
    ms = levels[0]
    for start, stop in pairwise(cuts):
        ms = levels.get(start, ms)
        checkout = any(a <= start < b for a, b in ranges)
        buckets[checkout, ms] += stop - start
    return {
        "slow_orders": sum(
            v for (order, t), v in buckets.items() if order and t >= 180
        ),
        "buckets": [
            {"checkout": order, "ms": t, "count": v}
            for (order, t), v in buckets.items()
        ],
    }


def solve(stats, ranks):
    """Exact extremes among integer-ms populations compatible with the old schema.

    Inputs come from symptom_scope.monitor and population_ranks.read on the
    same visible summary. None means we have no historical integer witness.
    It does not disprove a fractional measurement or the newer arithmetic median.
    """
    if not isinstance(stats, dict) or not isinstance(ranks, dict):
        return None
    common = ("requests", "slow", "orders")
    if any(type(ranks.get(k)) is not int or ranks[k] != stats.get(k) for k in common):
        return None
    counts = [stats.get(k) for k in (*common, "http_5xx", "failed", "card_refusals")]
    times = [ranks.get(k) for k in ("p50_ms", "p90_ms", "p99_ms")]
    if not all(type(v) is int and 0 <= v < 2**52 for v in (*counts, *times)):
        return None
    n, s, k, h, f, c = counts
    # Assign the f failures to any checkouts, including c refused cards.
    # Exactly h-f non-checkouts must be 5xx. Status does not constrain duration.
    if not (n and s <= n and c <= f <= k <= n and f <= h <= n - k + f):
        return None
    if (
        "page_4xx" in stats
        or ranks.get("legacy_possible") is not True
        or ranks.get("current_template", False) is not False
        or "checkout_p50_ms" not in ranks
    ):
        return None

    fast = n - s
    anchors = list(zip(_positions(n), times))
    if any((i < fast) != (v < 180) for i, v in anchors):
        return None
    if any(a > b or (i == j and a != b) for (i, a), (j, b) in pairwise(anchors)):
        return None
    levels = dict(anchors)
    m = ranks["checkout_p50_ms"]
    if m is None:
        earliest, latest = [(0, k)], [(n - k, n)]
    else:
        if not k or type(m) not in (int, float) or not 0 <= m < 2**52 or int(m) != m:
            return None
        m = int(m)
        # A checkout at global index p supplies the upper median. It needs
        # left and right checkout slots and must respect every strictly
        # smaller/larger anchor. Equal anchors allow ties in either direction.
        left = k // 2
        right = k - left - 1
        lo, hi = left, n - right - 1
        if m < 180:
            hi = min(hi, fast - 1)
        else:
            lo = max(lo, fast)
        for i, value in anchors:
            if value < m:
                lo = max(lo, i + 1)
            elif value > m:
                hi = min(hi, i - 1)
        if lo > hi:
            return None
        # Both placements can share a single sorted latency multiset.
        # Take the earliest (latest) possible checkout at EVERY rank. Since
        # the last s global positions are slow, this also optimizes their count.
        levels[lo] = levels[hi] = m
        earliest = [(0, left), (lo, lo + 1 + right)]
        latest = [(hi - left, hi + 1), (n - right, n)]

    # Extend each anchor to the next one, splitting at the slow threshold.
    # Avoid equality at the threshold unless a measured anchor requires it.
    # Then the two interpretations of "over 180" also agree on these examples.
    first_slow = min((t for t in levels.values() if t >= 180), default=181)
    levels.setdefault(fast, min(181, first_slow))
    levels.setdefault(0, min(179, min(levels.values())))
    return {
        "minimum": _witness(n, levels, earliest),
        "maximum": _witness(n, levels, latest),
    }
