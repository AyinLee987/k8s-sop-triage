"""Exact integer-ms witnesses for the current monitor's arithmetic checkout median."""

from itertools import product

from triage.monitor_witness import _witness
from triage.population_ranks import _bands, _centers, _positions


def _placements(bands, n, k, m):
    """Yield the coordinatewise earliest/latest center slots in each feasible band pair."""
    rank = k // 2
    upper = _centers(bands, n, k, rank)
    if k % 2:
        if int(m) == m:
            for start, stop, lo, hi in upper:
                if lo <= m <= hi:
                    yield ((start, int(m)),), ((stop, int(m)),)
        return

    if int(2 * m) != 2 * m:
        return
    total = int(2 * m)
    lower = _centers(bands, n, k, rank - 1)
    for (a, b, lo, hi), (c, d, low, high) in product(lower, upper):
        if a >= d:
            continue
        # x <= y, x+y = total. All positions between the centers can
        # inherit the previous value until the next fixed global rank.
        x = max(lo, total - high)
        if x > min(hi, total - low, total // 2):
            continue
        y = total - x
        # If the two positions are in the same band they must still be distinct.
        yield ((a, x), (max(c, a + 1), y)), ((min(b, d - 1), x), (d, y))


def solve(stats, ranks):
    """Return constructive slow-order extrema, or None outside the integer model.

    Inputs are symptom_scope.monitor and population_ranks.read for the same
    displayed measurement. The two witnesses need not share an unreported
    latency histogram. Missing checkout median means the field was not shown.
    """
    if not isinstance(stats, dict) or not isinstance(ranks, dict):
        return None
    common = ("requests", "slow", "orders")
    if any(type(ranks.get(key)) is not int or ranks[key] != stats.get(key) for key in common):
        return None
    counts = [stats.get(key) for key in (*common, "http_5xx", "failed", "card_refusals")]
    times = [ranks.get(key) for key in ("p50_ms", "p90_ms", "p99_ms")]
    if not all(type(v) is int and 0 <= v < 2**52 for v in (*counts, *times)):
        return None
    n, slow, k, h, f, refused = counts
    # Put min(h, f) of the 5xx on checkouts, including the refused cards.
    # The remaining failures may be 3xx/4xx. Status is independent of latency.
    pages = stats.get("page_4xx", 0)
    if type(pages) is not int or not 0 <= pages <= n - k:
        return None
    if not (n and slow <= n and refused <= f <= k <= n and refused <= h <= n - k - pages + f):
        return None
    # Modern wording explicitly describes non-2xx failures. Its arithmetic
    # median is still meaningful when every failure happens to be a 5xx.
    current = ranks.get("current_template", False)
    if (
        type(current) is not bool
        or (pages and not current)
        or ranks.get("legacy_possible") is not (not current and f <= h)
        or "checkout_p50_ms" not in ranks
    ):
        return None
    m = ranks["checkout_p50_ms"]
    if m is not None and (not k or type(m) not in (int, float) or not 0 <= m < 2**52):
        return None

    # Fix exact global ranks and split the sorted population into fast and
    # slow positions. The largest possible upper center is at most 2*m.
    fast = n - slow
    anchors = list(zip(_positions(n), times))
    limits = [(i, ms, ms) for i, ms in anchors]
    if fast:
        limits.append((fast - 1, 0, 179))
    if slow:
        limits.append((fast, 180, 2**53 - 1))
    bands = _bands(n, limits)
    if not bands:
        return None

    def build(centers, earliest):
        levels = dict(anchors)
        levels.update(centers)
        if slow:
            levels.setdefault(fast, 180)
        levels.setdefault(0, 0)
        # For fixed centers, taking every other checkout as early (late)
        # as possible minimizes (maximizes) the count in the slow suffix.
        if centers:
            left = right = (k - 1) // 2
            left_end, right_start = centers[0][0], centers[-1][0] + 1
            ranges = [(i, i + 1) for i, _ in centers]
            ranges.append((0, left) if earliest else (left_end - left, left_end))
            ranges.append((right_start, right_start + right) if earliest else (n - right, n))
        else:
            ranges = [(0, k)] if earliest else [(n - k, n)]
        return _witness(n, levels, ranges)

    pairs = _placements(bands, n, k, m) if m is not None else [((), ())]
    minimum = maximum = None
    for first, last in pairs:
        low, high = build(first, True), build(last, False)
        if minimum is None or low["slow_orders"] < minimum["slow_orders"]:
            minimum = low
        if maximum is None or high["slow_orders"] > maximum["slow_orders"]:
            maximum = high
    return {"minimum": minimum, "maximum": maximum} if minimum is not None else None
