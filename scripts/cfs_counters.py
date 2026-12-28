"""Pure counter checks shared by readers. No scenario or collection dependencies."""

import sys

from scripts.pod_metrics import PERIODS, THROTTLED, USAGE


class _Unmeasured(ValueError):
    """A bounded reason code suitable for validation records."""


def _members(row, metric):
    if metric in getattr(row, "invalid", ()):
        raise _Unmeasured("invalid_counter")
    if metric not in row:
        raise _Unmeasured("missing_metric")
    # Plain dictionaries from older parsers retain only the aggregated series.
    return getattr(row, "members", {}).get(metric, {None: row[metric]})


def _pairs(a, b, metric):
    left, right = _members(a, metric), _members(b, metric)
    if not left or left.keys() != right.keys():
        raise _Unmeasured("series_changed")
    pairs = {}
    for key, start in left.items():
        end = right[key]
        for point in (start, end):
            if not isinstance(point, (tuple, list)) or len(point) != 2:
                raise _Unmeasured("invalid_counter")
            value, ts = point
            if (
                type(value) not in (int, float)
                or not 0 <= value <= sys.float_info.max
                or (metric != USAGE and int(value) != value)
            ):
                raise _Unmeasured("invalid_counter")
            if type(ts) is not int or not 0 < ts < 2**63:
                raise _Unmeasured("missing_timestamp")
        if end[1] <= start[1]:
            raise _Unmeasured("not_refreshed")
        if end[0] < start[0]:
            raise _Unmeasured("counter_reset")
        pairs[key] = (start[0], end[0], start[1], end[1])
    return pairs


def _cpu_rate(a, b):
    return sum(
        (v1 - v0) / (t1 - t0) * 1_000_000
        for v0, v1, t0, t1 in _pairs(a, b, USAGE).values()
    )


def _period_counts(a, b):
    periods, hits = _pairs(a, b, PERIODS), _pairs(a, b, THROTTLED)
    if periods.keys() != hits.keys():
        raise _Unmeasured("unpaired_series")
    total = throttled = 0
    for key, (p0, p1, t0, t1) in periods.items():
        h0, h1, s0, s1 = hits[key]
        if (t0, t1) != (s0, s1):
            raise _Unmeasured("window_mismatch")
        if h0 > p0 or h1 > p1 or h1 - h0 > p1 - p0:
            raise _Unmeasured("invalid_counts")
        total += int(p1 - p0)
        throttled += int(h1 - h0)
    return throttled, total
