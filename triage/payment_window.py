"""Feasible payment call boundaries, using integer nanoseconds throughout.

For a paired observation (start, invoked, processed, paid), convert either
payment log tick to checkout time by adding the *same* unknown offset d,
then a private rounding remainder in 0..TICK-1. Treat checkout timestamps
as exact. These are model assumptions, not clock calibration.
"""

from __future__ import annotations

from itertools import pairwise

TICK = 1_000_000


def _integer(x):
    return type(x) is int and x >= 0


def _pair(start, invoked, processed, paid, limit):
    # Earliest allowed invocation is max(start, paid-limit). It must fit by
    # the last nanosecond of its tick. Processing must fit by paid. Since
    # invoked <= processed, choosing both events as early as allowed also
    # proves sufficiency, including when they share one printed millisecond.
    first = start if limit is None else max(start, paid - limit)
    return first - invoked - (TICK - 1), paid - processed


def offsets(rows, limit=None):
    """Closed common offset interval for fixed pairs and an optional paid-invoked cap."""
    if not isinstance(rows, list) or not rows or (limit is not None and not _integer(limit)):
        raise ValueError("invalid payment observations or limit")
    low = high = None
    for row in rows:
        if not isinstance(row, tuple) or len(row) != 4 or not all(map(_integer, row)):
            raise ValueError("expected four nonnegative integer times")
        start, invoked, processed, paid = row
        if start > paid or invoked > processed or invoked % TICK or processed % TICK:
            raise ValueError("invalid order or payment resolution")
        left, right = _pair(start, invoked, processed, paid, limit)
        low = left if low is None else max(low, left)
        high = right if high is None else min(high, right)
    return (low, high) if low <= high else None


def max_gap_range(rows, *, skew=None):
    """Sharp extrema of the largest gap from a payment log to checkout success.

    The earliest invocation and processing instants are attained together
    at the smallest feasible offset. Both latest instants are attainable
    together at the largest offset. No independence between offsets is used.
    """
    if skew is not None and not _integer(skew):
        raise ValueError("invalid clock uncertainty")
    interval = offsets(rows)
    if not interval:
        return None
    low, high = interval
    if skew is not None:
        low, high = max(low, -skew), min(high, skew)
        if low > high:
            return None
    result = {}
    for index, marker in ((1, "invoked"), (2, "processed")):
        latest = (min(t[3], t[index] + high + TICK - 1) for t in rows)
        earliest = (max(t[0], t[index] + low) for t in rows)
        result[marker] = (
            max(t[3] - x for t, x in zip(rows, latest, strict=True)),
            max(t[3] - x for t, x in zip(rows, earliest, strict=True)),
        )
    return result


def align(orders, charges):
    """Maximize the number of visible pairs compatible with one constant shift.

    Use only separated histories. If one payment fits two orders, or two
    payments fit one order at any common shift, do not decide between them.
    The feasible offset set for one edge is an integer interval. Sweep every
    boundary, including offsets far from zero. Never force a total match.
    """
    for group in (orders, charges):
        if not isinstance(group, list) or not group:
            raise ValueError("expected a nonempty list of intervals")
        for pair in group:
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or not all(map(_integer, pair))
                or pair[0] > pair[1]
            ):
                raise ValueError("invalid interval")
    if any(i % TICK or p % TICK for i, p in charges):
        raise ValueError("payment logs must use integral ticks")
    if len(orders) * len(charges) > 16_384:
        return None
    for group in (orders, charges):
        if any(a[1] >= b[0] for a, b in pairwise(group)):
            return None
    points = {}
    for a, (start, paid) in enumerate(orders):
        for b, (invoked, processed) in enumerate(charges):
            low, high = _pair(start, invoked, processed, paid, None)
            if low <= high:
                points.setdefault(low, []).append((a, b))
                points.setdefault(high + 1, []).append((a, b))

    active, spans = set(), []
    previous = None
    for point, changes in sorted(points.items()):
        if active:
            spans.append((previous, point - 1, frozenset(active)))
        active.symmetric_difference_update(changes)
        if len({a for a, b in active}) != len(active) or len({b for a, b in active}) != len(active):
            return None
        previous = point
    if not spans:
        return None
    # If one maximum edge set occurred on two disjoint segments, all its
    # intervals would cover the intervening shifts as well. At a global
    # maximum no extra edges can intervene. Distinct peaks are genuine ties.
    peak = max(len(edges) for _, _, edges in spans)
    maxima = [s for s in spans if len(s[2]) == peak]
    if len(maxima) != 1:
        return {"peak": peak, "ties": len(maxima)}
    low, high, chosen = maxima[0]
    return {
        "peak": peak,
        "ties": 1,
        "pairs": sorted(chosen),
        "interval": (low, high),
        "with_other_pair": max((len(edges) for _, _, edges in spans if edges - chosen), default=0),
    }
