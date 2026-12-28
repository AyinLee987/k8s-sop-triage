"""Check paired CFS counters against the same container's independent cpu.stat reads."""

from itertools import pairwise


def _integers(values, size):
    return (
        isinstance(values, (tuple, list))
        and len(values) == size
        and all(type(x) is int for x in values)
    )


def _point(point):
    return (
        _integers(point, 3)
        and 946684800000 <= point[0] < 4102444800000
        and 0 <= point[1] <= point[2] < 2**53
    )


def _ordered(a, b):
    return a[0] < b[0] and 0 <= b[1] - a[1] <= b[2] - a[2]


def _bounds(t, log):
    left = next((list(x) for x in reversed(log) if x[0] <= t - 250), None)
    right = next((list(x) for x in log if x[0] >= t + 250), None)
    return [left, right]


def check_member(row, log):
    """Classify the paired window only after both endpoints pass the process cross-check.

    All points are [epoch_ms, throttled periods, periods]. Identity is checked upstream.
    The returned bounds are the nearest observations outside each 250 ms guard band.
    """
    bounds = {"first": [None, None], "last": [None, None]}

    def result(reason, state="unknown"):
        return {"state": state, "reason": reason, "bounds": bounds}

    if not isinstance(row, dict) or row.get("status") != "ok":
        return result("member_unavailable")
    first, last, counts = row.get("first"), row.get("last"), row.get("counts")
    if not (_point(first) and _point(last) and _ordered(first, last)):
        return result("invalid_window")
    if not _integers(counts, 2) or list(counts) != [
        last[1] - first[1],
        last[2] - first[2],
    ]:
        return result("invalid_counts")
    if not isinstance(log, (tuple, list)) or not log:
        return result("missing_log")
    if not all(map(_point, log)) or not all(_ordered(a, b) for a, b in pairwise(log)):
        return result("invalid_log")

    bounds = {key: _bounds(row[key][0], log) for key in bounds}
    for key, (left, right) in bounds.items():
        point = row[key]
        if left is None or right is None:
            return result(f"{key}_unbracketed")
        if point[0] - left[0] > 2000 or right[0] - point[0] > 2000:
            return result(f"{key}_too_far")
        if not (_ordered(left, point) and _ordered(point, right)):
            return result(f"{key}_incompatible")

    hits, periods = counts
    if periods < 50:
        return result("too_few_periods")
    if 2 * hits >= periods:
        return result("verified", "high")
    if 20 * hits <= periods:
        return result("verified", "low")
    return result("intermediate")
