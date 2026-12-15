"""Conditional timing bounds for the delayed frontend poll, never proof of inclusion.

Use only widths measured from the poll's since-time to the rounded collection
end. The other pilot branch counts sleeps and has no such end-time bound.
"""

from collections import defaultdict

_SECOND = 1_000_000_000
_HALF = _SECOND // 2


def _bounds(width_s, slack_s):
    if type(width_s) is not int or width_s <= 0:
        raise ValueError("expected a positive integer window width")
    if type(slack_s) is not int or slack_s not in (0, 1, 5, 15, 30):
        raise ValueError("unsupported clock slack")
    return width_s * _SECOND, slack_s * _SECOND


def _classify(end, width, slack):
    if type(end) is not int:
        raise ValueError("expected integer nanoseconds relative to window start")
    if end < -slack:
        return "early"
    if end > width + slack + _HALF:
        return "late"
    if slack <= end <= width - slack - _HALF:
        return "interior"
    return "boundary"


def partition(end_relative_ns, width_s, slack_s) -> str:
    """Compare a completion with closed windows allowing independent endpoint errors.

    Each endpoint may move by slack_s in either direction, plus half a second
    at the end for rounding. Interior means compatible with every such window.
    """
    return _classify(end_relative_ns, *_bounds(width_s, slack_s))


def _peak(points):
    # Starts (+1) precede stops (-1) at a tie: even a single common instant fits.
    active = peak = 0
    for _, change in sorted(points, key=lambda p: (p[0], -p[1])):
        active += change
        peak = max(peak, active)
    return peak


def assess(samples, width_s, slack_s) -> dict:
    """Take one (positive Pod alias, relative end ns) pair per distinct request.

    shared_outside_min assumes one fixed offset per Pod for both endpoints.
    Independent endpoint errors need not obey that stronger assumption.
    """
    width, slack = _bounds(width_s, slack_s)
    counts = {"early": 0, "late": 0, "interior": 0, "boundary": 0}
    points = defaultdict(list)
    try:
        rows = iter(samples)
    except TypeError:
        raise ValueError("expected an iterable of samples") from None
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            raise ValueError("expected a Pod alias and relative end time")
        target, end = row
        if type(target) is not int or target <= 0:
            raise ValueError("expected a positive integer Pod alias")
        kind = _classify(end, width, slack)
        counts[kind] += 1
        if kind == "boundary":
            # For the most generous rounded end, delta <= t <= width + delta + 0.5s.
            # Only boundary rows constrain delta. Interior rows fit every choice.
            left = max(-slack, end - width - _HALF)
            right = min(slack, end)
            points[target].extend(((left, 1), (right, -1)))
    outside = counts["early"] + counts["late"] + counts["boundary"]
    counts["shared_outside_min"] = outside - sum(
        _peak(events) for events in points.values()
    )
    return counts
