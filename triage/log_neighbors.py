"""Counts near an *effective* empty container-time window, never log contents.

Input must be the rows left by both text filters on the original snapshot.
The old printed footer alone does not have their timestamps. Intervals are
closed and expressed in integer milliseconds, as in the pinned time filter.
"""

from __future__ import annotations

from bisect import bisect_left

EDGES = (100, 1_000, 5_000, 30_000)
_SIDES = ("before", "after")


def _positive(value):
    return type(value) is int and value > 0


def _validate(summary):
    if (
        not isinstance(summary, dict)
        or summary.keys() != set(_SIDES)
        or any(
            not isinstance(row, list)
            or len(row) != len(EDGES) + 1
            or any(type(n) is not int or n < 0 for n in row)
            for row in summary.values()
        )
        or not any(any(row) for row in summary.values())
    ):
        raise ValueError("invalid time buckets")


def summarize(stamps, *, left_ms, right_ms, expected):
    """Count the distances of all text matches when time removed every row."""
    if not (
        _positive(left_ms)
        and _positive(right_ms)
        and left_ms <= right_ms
        and _positive(expected)
        and isinstance(stamps, (list, tuple))
        and len(stamps) == expected
    ):
        raise ValueError("incomplete time evidence")
    summary = {side: [0] * (len(EDGES) + 1) for side in _SIDES}
    for stamp in stamps:
        # A missing or zero timestamp passes the pinned time filter. An
        # in-window timestamp must pass too, including either endpoint.
        if not _positive(stamp) or left_ms <= stamp <= right_ms:
            raise ValueError("not a verified empty time selection")
        if stamp < left_ms:
            summary["before"][bisect_left(EDGES, left_ms - stamp)] += 1
        else:
            summary["after"][bisect_left(EDGES, stamp - right_ms)] += 1
    return summary


def eligible(summary, *, before_ms, after_ms):
    """Tight bounds given just these buckets, before capping the number displayed."""
    _validate(summary)
    lo = hi = 0
    for side, expansion in zip(_SIDES, (before_ms, after_ms), strict=True):
        if type(expansion) is not int or expansion < 0:
            raise ValueError("invalid time expansion")
        for i, count in enumerate(summary[side]):
            if expansion > (EDGES[i - 1] if i else 0):
                hi += count
            if i < len(EDGES) and expansion >= EDGES[i]:
                lo += count
    return [lo, hi]


def nearest(summary):
    """Give each side's inclusive distance range. No upper bound for the overflow bucket."""
    _validate(summary)
    result = {}
    for side in _SIDES:
        for i, count in enumerate(summary[side]):
            if count:
                result[side] = [1 + (EDGES[i - 1] if i else 0), EDGES[i] if i < len(EDGES) else None]
                break
    return result


def suggest(summary, *, limit, quantum_ms):
    """Minimum one-sided expansion that certifies a nearest row will be displayed.

    Only consider the same merged input, predicates, precision and limit. An
    unknown direction, unbounded distance or possible eviction means abstain.
    """
    if (
        (limit is not None and not _positive(limit))
        or type(quantum_ms) is not int
        or quantum_ms not in (1, 1000)
    ):
        raise ValueError("unsupported display limit or time precision")
    bounds = nearest(summary)
    side = min(bounds, key=lambda name: bounds[name][0])
    first, last = bounds[side]
    if last is None or any(s != side and pair[0] == first for s, pair in bounds.items()):
        return None
    step = ((last + quantum_ms - 1) // quantum_ms) * quantum_ms
    plan = {"before_ms": 0, "after_ms": 0}
    plan[side + "_ms"] = step
    # The pinned tool keeps the latest rows. Looking backwards, the nearest
    # row is always last. Looking forwards, newer rows can evict it.
    if side == "after" and limit is not None and eligible(summary, **plan)[1] > limit:
        return None
    return plan
