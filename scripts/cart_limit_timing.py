"""Use log append order and host read intervals when the lab's wall clock steps."""

import itertools

from triage import locust_pages
from triage.log_time import NS


def require(ok):
    if not ok:
        raise ValueError("unverified append order or load snapshot")


def newer(before, after):
    """Match a unique two-line boundary. Do not guess on duplicate anchors or truncation."""
    anchor = before.splitlines()[-2:]
    lines = after.splitlines()
    require(len(anchor) == 2 and all(anchor))
    positions = [i + 2 for i in range(len(lines) - 1) if lines[i : i + 2] == anchor]
    require(len(positions) == 1)
    return "\n".join(lines[positions[0] :])


def counters(lines):
    """Keep the most recent two printed totals and test for forward progress."""
    rows = []
    for i, line in enumerate(lines, 1):
        if "Aggregated" not in line:
            continue
        value = locust_pages._row(line, i, total=True)
        require(value and value[0] == ("", "Aggregated"))
        data = value[1]
        rows.append([data["n"], data["failures"]])
    require(len(rows) >= 2)
    return rows[-2:]


def inside(first, last):
    """Host-side timestamps are relative to the completed creation request."""
    for point in (first, last):
        require(point.keys() == {"start", "end", "seen", "totals"})
        require(all(type(point[k]) is int for k in ("start", "end", "seen")))
        require(
            0 < point["start"] <= point["end"] < 180 * NS
            and point["end"] - point["start"] <= 2 * NS
        )
        require(len(point["totals"]) == 2)
        for n, failed in point["totals"]:
            require(type(n) is type(failed) is int and 0 <= failed <= n < 2**53)
    require(first["end"] < last["start"] and 0 < first["seen"] < last["seen"] < 32)
    rows = first["totals"] + last["totals"]
    for (n0, f0), (n1, f1) in itertools.pairwise(rows):
        require(n1 > n0 and 0 <= f1 - f0 <= n1 - n0)
    span = (last["start"] + last["end"]) // 2 - (first["start"] + first["end"]) // 2
    return {
        "count": rows[-1][0] - rows[1][0],
        "failed": rows[-1][1] - rows[1][1],
        "span_ns": span,
    }
