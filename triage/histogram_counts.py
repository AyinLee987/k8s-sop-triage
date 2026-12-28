"""Bound a threshold count from one complete set of cumulative duration increments.

All times are integer nanoseconds. The caller must establish a common population,
valid counter increments and any uncertainty bounds on the sum independently.
"""

from __future__ import annotations


def _require(valid):
    if not valid:
        raise ValueError("inconsistent histogram increments")


def at_least(
    total: int,
    buckets: dict[int, int],
    threshold: int,
    *,
    sum_range: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """The smallest and largest possible counts >= threshold, without interpolation.

    buckets maps each finite inclusive upper limit to the count at or below
    that limit. total includes observations above the last finite bucket.
    """
    _require(
        type(total) is int and total >= 0 and type(threshold) is int and threshold > 0
    )
    _require(
        type(buckets) is dict
        and all(
            type(t) is int and t >= 0 and type(n) is int and 0 <= n <= total
            for t, n in buckets.items()
        )
    )
    if sum_range is not None:
        _require(
            type(sum_range) is tuple
            and len(sum_range) == 2
            and all(type(x) is int for x in sum_range)
            and 0 <= sum_range[0] <= sum_range[1]
        )
    low = previous = known = ambiguous = least = most = 0
    step = 1
    room = 0
    for high, n in [*sorted(buckets.items()), (None, total)]:
        count = n - previous
        _require(count >= 0)
        if count:
            least += low * count
            if low >= threshold:
                known += count
            if low < threshold and (high is None or high >= threshold):
                # Start by placing all ambiguous observations just below the threshold
                # for the largest sum, or at the bin floor for the smallest sum.
                ambiguous = count
                step = threshold - low
                room = None if high is None else high - (threshold - 1)
                most += count * (threshold - 1)
            elif high is None:
                most = None
            else:
                most += count * high
        if high is not None:
            low = high + 1
        previous = n
    if sum_range is None:
        return known, known + ambiguous
    a, b = sum_range
    # Each additional slow observation increases the minimum by step and the
    # maximum by room. An unbounded final bin may absorb any excess.
    upper = min(ambiguous, (b - least) // step)
    lower = 0
    if most is not None and a > most:
        _require(room != 0)
        lower = 1 if room is None else (a - most + room - 1) // room
    _require(lower <= upper)
    return known + lower, known + upper
