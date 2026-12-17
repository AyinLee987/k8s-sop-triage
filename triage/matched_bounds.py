"""Conservative slow-checkout bounds for a known subset of one monitor poll."""

from bisect import bisect_left, bisect_right
from itertools import pairwise
from math import nextafter

from triage.rank_slots import _bands, _centers, _positions, _rounded

_MAX = nextafter(float(2**63), 0.0)


def _duration(value):
    return type(value) in (int, float) and 0 <= value <= _MAX


def _remaining(stats, n, slow, known):
    """Translate constraints on sorted population ranks into ranks of missing rows."""
    anchors = []
    fast = n - slow
    if fast:
        anchors.append((fast - 1, 0, nextafter(180.0, 0.0)))
    if slow:
        anchors.append((fast, 180, _MAX))
    for i, name in zip(_positions(n), ("p50_ms", "p90_ms", "p99_ms")):
        value = stats.get(name)
        if value is None:
            continue
        if not n or type(value) is not int or not _duration(value) or float(value) != value:
            return None
        # Only integral floats exist above 2**52. Else honor round-to-even ties.
        interval = _rounded(value) if value <= 2**52 else (value, value)
        anchors.append((i, *interval))

    missing = n - len(known)
    constraints = [(missing - 1, 0, _MAX)] if missing else []
    for i, lower, upper in anchors:
        # At most i rows can be below lower and at least i+1 must be <= upper.
        first = i - bisect_left(known, lower)
        last = i - bisect_right(known, upper)
        if first < 0 or last >= missing:
            return None
        if first < missing:
            constraints.append((first, lower, _MAX))
        if last >= 0:
            constraints.append((last, 0, upper))
    if not missing:
        return []
    return _bands(missing, constraints) or None


def _order_centers(bands, n, k, rank, fast, bounds):
    """Reserve enough positions on each side of 180 ms for the other orders."""
    low, high = bounds
    for first, last, lo, hi in _centers(bands, n, k, rank):
        if rank < k - high:
            # At least k - high orders are fast. Their last possible slot is fast - 1.
            last = min(last, fast - (k - high) + rank)
        elif rank >= k - low:
            # At least low orders are slow. Their first possible slot is fast.
            first = max(first, fast + rank - (k - low))
        if first <= last:
            yield first, last, lo, hi


def compatible_ranks(stats, bounds):
    """Check populated, versioned counters with no access to individual completions.

    The caller validates counts, field types, and the presence of the exact
    checkout median. A failed poll can still have internally consistent rows.
    """
    n, slow, orders = (stats[key] for key in ("requests", "slow_180ms", "checkout_attempts"))
    if n >= 2**63 or not (bands := _remaining(stats, n, slow, [])):
        return False
    if not orders:
        return True
    m = stats["checkout_p50_ms"]
    if not _duration(m) or float(m) != m:
        return False
    middle = orders // 2
    fast = n - slow
    upper = list(_order_centers(bands, n, orders, middle, fast, bounds))
    if orders % 2:
        return any(lo <= m <= hi for _, _, lo, hi in upper)
    # The two centers must occupy distinct slots. Preserve fractional
    # durations and the collector's floating point arithmetic for the mean.
    return any(
        i < j and (lo + a) / 2 <= m <= (hi + b) / 2
        for i, _, lo, hi in _order_centers(bands, n, orders, middle - 1, fast, bounds)
        for _, j, a, b in upper
    )


def _possible_center(orders, bands, k, median):
    """Reject gaps between allowed values even if their envelope contains the median."""
    missing_orders = k - len(orders)
    if k % 2:
        return median in orders or (missing_orders > 0 and any(a <= median <= b for _, a, b in bands))
    # Two already observed centers must also be adjacent among known orders.
    if any((a + b) / 2 == median for a, b in pairwise(orders)):
        return True
    if not missing_orders:
        return False
    for i, (size, lo, hi) in enumerate(bands):
        # At least one center is unknown. Check its possible means with
        # an observed order or a distinct unobserved slot.
        j = bisect_left(orders, median, key=lambda ms: (ms + hi) / 2)
        if j < len(orders) and (orders[j] + lo) / 2 <= median:
            return True
        if missing_orders >= 2:
            for _, a, b in bands[i + (size == 1) :]:
                if (lo + a) / 2 <= median <= (hi + b) / 2:
                    return True
    return False


def _median(known_orders, bands, fast, missing, left, right, maximize):
    """Take left fast and right slow missing checkouts at their joint extremes."""
    if maximize:
        ranges = ((fast - left, fast), (missing - right, missing))
    else:
        ranges = ((0, left), (fast, fast + right))

    def pick(rank):
        # Merge the chosen runs of identical endpoint values with known orders.
        start = 0
        for size, lower, upper in bands:
            end = start + size
            count = sum(max(0, min(end, b) - max(start, a)) for a, b in ranges)
            start = end
            if not count:
                continue
            value = upper if maximize else lower
            before = bisect_left(known_orders, value)
            if rank < before:
                return known_orders[rank]
            if rank < before + count:
                return value
            rank -= count
        return known_orders[rank]

    k = len(known_orders) + left + right
    if k % 2:
        return pick(k // 2)
    return (pick(k // 2 - 1) + pick(k // 2)) / 2


def infer(stats: dict, matched: list[tuple[bool, int | float]]) -> dict | None:
    """Bound slow checkouts and ask whether every slow request is a checkout.

    Each tuple is one distinct confirmed completion, even if values repeat.
    Missing ranks impose no constraint. The arithmetic median is unrounded,
    while overall ranks are rounded. Interior float values need not be attainable.
    """
    if not isinstance(stats, dict) or not isinstance(matched, list):
        return None
    n, s, k = (stats.get(name) for name in ("requests", "slow_180ms", "checkout_attempts"))
    if any(type(v) is not int or not 0 <= v < 2**63 for v in (n, s, k)):
        return None
    if max(s, k, len(matched)) > n or stats.get("observation_error") or stats.get("invalid_requests"):
        return None
    known, orders = [], []
    for row in matched:
        if (
            not isinstance(row, tuple)
            or len(row) != 2
            or type(row[0]) is not bool
            or not _duration(row[1])
        ):
            return None
        known.append(float(row[1]))
        if row[0]:
            orders.append(float(row[1]))
    known.sort()
    orders.sort()
    fast = bisect_left(known, 180)
    fast_order = bisect_left(orders, 180)
    slow_order = len(orders) - fast_order
    fast_other = fast - fast_order
    slow_other = len(known) - fast - slow_order
    # For x slow checkouts the four cells are x, k-x, s-x, n-s-k+x.
    low = max(slow_order, k + s + fast_other - n)
    high = min(k - fast_order, s - slow_other)
    if low > high or (bands := _remaining(stats, n, s, known)) is None:
        return None

    median = stats.get("checkout_p50_ms")
    if median is not None:
        if not k or not _duration(median) or float(median) != median:
            return None
        if not _possible_center(orders, bands, k, median):
            return None

        # Increasing x replaces a missing fast checkout by a slow one.
        # Both extreme medians are monotone, so trim the two impossible tails.
        def bound(x, maximize):
            return _median(
                orders, bands, n - s - fast, n - len(known), k - x - fast_order, x - slow_order, maximize
            )

        candidates = range(low, high + 1)
        first = bisect_left(candidates, median, key=lambda x: bound(x, True))
        stop = bisect_right(candidates, median, key=lambda x: bound(x, False))
        if first >= stop:
            return None
        low, high = candidates[first], candidates[stop - 1]
    decision = "unknown" if not s else "yes" if low == s else "no" if high < s else "unknown"
    return {"low": low, "high": high, "decision": decision}
