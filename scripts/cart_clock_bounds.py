"""Classify serial cart calls enclosed by a same-clock HTTP span, in nanoseconds."""

_SLOW_NS = 180_000_000


def judge(
    total: int,
    detail: int | None = None,
    add: int | None = None,
    *,
    bounds: bool = False,
) -> tuple[bool | None, bool | None]:
    """Return slow, fast or unknown for the product lookup and cart write."""
    if type(bounds) is not bool:
        raise ValueError("bounds must be a boolean")
    if type(total) is not int or total <= 0:
        raise ValueError("total must be a positive integer")
    remaining = total
    for duration in (detail, add):
        if duration is not None:
            if type(duration) is not int or duration <= 0:
                raise ValueError("visible durations must be positive integers")
            remaining -= duration
    if remaining < 0:
        raise ValueError("serial calls exceed the enclosing span")

    # Remaining time also includes unmeasured frontend work.
    missing = False if bounds and remaining < _SLOW_NS else None
    return (
        missing if detail is None else detail >= _SLOW_NS,
        missing if add is None else add >= _SLOW_NS,
    )
