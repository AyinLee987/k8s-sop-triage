"""Locate a latency threshold relative to a rejected Charge, in nanoseconds."""

from __future__ import annotations

THRESHOLD_NS = 180_000_000


def _validate(*values):
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("expected nonnegative integer nanoseconds")


def reference(total_upper: int, pre_lower: int, pre_upper: int, end_lower: int) -> str:
    """Use only the independent clock bounds from the caller and dependency stubs."""
    _validate(total_upper, pre_lower, pre_upper, end_lower)
    # The lower bounds start at GetCart, the upper bounds at the outer caller.
    # Charge entry and rejection measured from different origins need no ordering.
    if not (
        pre_lower <= pre_upper <= total_upper and pre_lower <= end_lower <= total_upper
    ):
        raise ValueError("inconsistent rejection timing bounds")
    if total_upper < THRESHOLD_NS:
        return "fast"
    if pre_lower >= THRESHOLD_NS:
        return "before"
    if pre_upper < THRESHOLD_NS <= end_lower:
        return "during"
    # No independent upper bound on Charge end can establish a crossing after it.
    return "unknown"


def examine(
    total: int, *, start: int | None = None, duration: int | None = None
) -> str:
    """Return a phase only if every compatible nested Charge span agrees."""
    _validate(total)
    earliest_start = 0 if start is None else start
    shortest = 0 if duration is None else duration
    _validate(earliest_start, shortest)
    earliest_end = earliest_start + shortest
    if earliest_end > total:
        raise ValueError("Charge span outside PlaceOrder")
    latest_start = total - shortest if start is None else start
    latest_end = total if start is None or duration is None else earliest_end

    if total < THRESHOLD_NS:
        return "fast"
    if earliest_start >= THRESHOLD_NS:
        return "before"
    if latest_start < THRESHOLD_NS <= earliest_end:
        return "during"
    if latest_end < THRESHOLD_NS:
        return "after"
    return "unknown"
