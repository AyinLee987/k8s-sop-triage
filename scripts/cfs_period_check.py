"""Bracket CFS counter endpoints by ordered enforcement periods, not wall time."""

import json
from collections import Counter
from itertools import pairwise
from pathlib import Path

from experiments.business.cfs_probe_pod import CASES, NAMES
from scripts import cfs_live


def _vector(value, n):
    return (
        isinstance(value, (list, tuple))
        and len(value) == n
        and all(type(x) is int for x in value)
    )


def _bracket(periods, target):
    # Strict comparisons retain every point of a plateau in the uncertainty set.
    lo = next((i for i in reversed(range(len(periods))) if periods[i] < target), None)
    hi = next((i for i, p in enumerate(periods) if p > target), None)
    if lo is None or hi is None or periods[hi] - periods[lo] > 20:
        return None
    return [lo, hi]


def _sane(points):
    return all(0 <= h <= p < 2**53 for _, h, p in points) and all(
        0 <= b[1] - a[1] <= b[2] - a[2] for a, b in pairwise(points)
    )


def check(row, trace):
    """Require identity upstream. The clock field is never used for sorting or pairing."""
    bounds = None
    interval = None

    def result(reason, state="unknown", compatible=False):
        return {
            "state": state,
            "reason": reason,
            "compatible": compatible,
            "bounds": bounds,
            "interval": interval,
        }

    if (
        not isinstance(row, dict)
        or row.get("status", "ok") != "ok"
        or not _vector(row.get("counts"), 2)
        or not isinstance(trace, (tuple, list))
        or len(trace) < 2
    ):
        return result("unavailable")
    points = [row.get("first"), row.get("last")]
    if not all(_vector(x, 3) for x in [*points, *trace]):
        return result("bad_shape")
    # Phase one sees only denominators.
    p0, p1 = (p[2] for p in points)
    periods = [sample[2] for sample in trace]
    if not (
        0 <= p0 < p1 < 2**53
        and p1 - p0 == row["counts"][1]
        and all(0 <= l <= r < 2**53 for l, r in pairwise(periods))
    ):
        return result("bad_periods")
    windows = [_bracket(periods, p) for p in (p0, p1)]
    if None in windows:
        return result("period_range")
    bounds = windows
    if (
        not _sane(points)
        or not _sane(trace)
        or row["counts"][0] != points[1][1] - points[0][1]
    ):
        return result("bad_hits")
    # Phase two compares numerators only after the four indices are fixed.
    edges = [(trace[i][1], trace[j][1]) for i, j in bounds]
    if any(not lo <= x[1] <= hi for x, (lo, hi) in zip(points, edges, strict=True)):
        return result("hit_range")
    (a, b), (c, d) = edges
    size = p1 - p0
    interval = [max(0, c - b), min(size, d - a)]
    if not interval[0] <= row["counts"][0] <= interval[1]:
        return result("inconsistent_interval")
    if size < 50:
        return result("too_few", compatible=True)
    if 2 * interval[0] >= size:
        return result("verified", "high", True)
    if 20 * interval[1] <= size:
        return result("verified", "low", True)
    return result("uncertain", compatible=True)


def _side_increments(row, trace, verdict):
    """Post-hoc sensitivity only. Keep the registered gates unchanged."""
    return verdict["compatible"] and all(
        _sane([trace[i], row[label], trace[j]])
        for label, (i, j) in zip(("first", "last"), verdict["bounds"], strict=True)
    )


def assess(data):
    previous = cfs_live.assess(data)
    entries = {(pod, name): data["pods"][pod][name] for pod in CASES for name in NAMES}
    cross = Counter()
    switched = Counter()
    stricter = {"paired": 0, "swapped": 0}
    records = {}
    for key, row in entries.items():
        pod, name = key
        actual = check(row, row["process"])
        stricter["paired"] += int(_side_increments(row, row["process"], actual))
        actual["counts"] = row["counts"]
        actual["clock"] = previous["pods"][pod]["members"][NAMES.index(name)]["state"]
        records[f"{pod}/{name}"] = actual
        for other, record in entries.items():
            if key == other:
                continue
            test = check(row, record["process"])
            stricter["swapped"] += int(_side_increments(row, record["process"], test))
            label = "compatible" if test["compatible"] else test["reason"]
            cross[label] += 1
            if key[0] == other[0] and key[0] in ("app-only", "aux-only"):
                switched[label] += 1
    allow = all(
        records[k]["state"] == "high" for k in ("app-only/server", "aux-only/shipper")
    )
    return {
        "members": records,
        "off_diagonal": dict(cross),
        "opposite": dict(switched),
        "posthoc_side_increments": stricter,
        "both_high_confirmed": allow,
        "both_sides_confirmed": bool(
            allow
            and all(
                records[k]["state"] == "low"
                for k in ("app-only/shipper", "aux-only/server")
            )
            and switched["hit_range"] + switched["period_range"] == 4
        ),
    }


def evidence(filename):
    path = Path(__file__).resolve().parents[1] / "docs" / filename
    return assess(json.loads(path.read_text("utf8")))


if __name__ == "__main__":
    for name in ("CFS_LIVE.json", "CFS_PERIOD_REPLAY.json"):
        print(name, json.dumps(evidence(name), indent=2))
