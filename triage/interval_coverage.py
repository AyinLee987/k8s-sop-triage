"""Bound the time with no timer callback while all specified calls were in flight."""

from __future__ import annotations

import math
from itertools import pairwise


def _point(x):
    return type(x) in (int, float) and -math.inf < x < math.inf


def longest_gap(windows, ticks, *, same_clock=None, complete=None):
    """Return milliseconds, or None when an interval cannot be reconstructed.

    Inputs are numeric times in milliseconds on the same monotonic clock. The
    caller verifies one uninterrupted worker and a complete callback stream.
    Intervals split by the edge of the shared window contribute only the part
    inside. Silence here does not prove a particular cause or even RPC arrival.
    """
    if same_clock is not True or complete is not True:
        return None
    if (
        type(windows) not in (list, tuple)
        or not windows
        or type(ticks) not in (list, tuple)
        or len(ticks) < 2
    ):
        return None
    if not all(
        type(w) in (list, tuple) and len(w) == 2 and all(map(_point, w)) and w[0] < w[1] for w in windows
    ):
        return None
    if not all(map(_point, ticks)) or any(x >= y for x, y in pairwise(ticks)):
        return None
    lo = max(w[0] for w in windows)
    hi = min(w[1] for w in windows)
    if not ticks[0] <= lo < hi <= ticks[-1]:
        return None
    return max(min(y, hi) - max(x, lo) for x, y in pairwise(ticks) if y > lo and x < hi)
