"""Fixed-size position ranges for frontend request and checkout latency ranks."""

import itertools
from math import inf, nextafter


def _positions(n):
    # Match the observer's float multiplication and zero-based pick exactly.
    return [min(n - 1, int(n * q)) for q in (0.5, 0.9, 0.99)]


def _rounded(value):
    # Python round() includes both half-unit ties for an even result and
    # neither for an odd one. Endpoints are representable for value < 2**52.
    lo, hi = value - 0.5, value + 0.5
    if value % 2:
        lo, hi = nextafter(lo, inf), nextafter(hi, -inf)
    return max(0, lo), hi


def _bands(n, anchors):
    """Compress sorted positions with the same admissible duration interval."""
    cuts = sorted({0, n, *(j for i, _, _ in anchors for j in (i, i + 1))})
    result = []
    for start, stop in itertools.pairwise(cuts):
        lo = max((a for i, a, _ in anchors if i <= start), default=0)
        hi = min((b for i, _, b in anchors if i >= start), default=inf)
        if lo > hi:
            return []
        size = stop - start
        if result and result[-1][1:] == (lo, hi):
            size += result.pop()[0]
        result.append((size, lo, hi))
    return result


def _centers(bands, n, k, rank):
    """The j-th checkout can only be at global position j through j+n-k (zero based)."""
    offset = 0
    for size, lo, hi in bands:
        first, last = max(offset, rank), min(offset + size - 1, rank + n - k)
        if first <= last:
            yield first, last, lo, hi
        offset += size
