"""Relaxed matching of listed durations against printed log times.

Quote completion and currency conversion are possible earlier events. Any
such start may be reused. Each indexed payment entry can explain at most
one position. A full match is never evidence of common request identity.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import deque

from triage import (
    clock_evidence,
    grading_feedback,
    reported_series,
    series_window,
    trajectory,
)

_MS = 1_000_000
TOLERANCES_US = (0, 500, 1000, 2000, 5000, 10000, 50000)
_STARTS = {"quote_end", "converted"}


def _matching(graph):
    """Maximum cardinality plus an independently checkable upper bound.

    Walk alternating paths from unmatched sample positions. The reachable
    positions collectively require more distinct charges than are available
    in their union of neighbours. Isolated positions are reported separately.
    """
    left, right = {}, {}
    for start in range(len(graph)):
        queue = deque([start])
        links = {}
        end = None
        while queue and end is None:
            i = queue.popleft()
            for j in graph[i]:
                if j in links:
                    continue
                links[j] = i
                if j not in right:
                    end = j
                    break
                queue.append(right[j])
        while end is not None:
            i = links[end]
            previous = left.get(i)
            left[i], right[end] = end, i
            end = previous

    missing = {i for i, edges in enumerate(graph) if not edges}
    competing = set(range(len(graph))) - left.keys() - missing
    queue = deque(sorted(competing))
    candidates = set()
    while queue:
        for j in graph[queue.popleft()]:
            if j in candidates:
                continue
            candidates.add(j)
            i = right[j]
            if i not in competing:
                queue.append(i)
                competing.add(i)
    if len(left) != len(graph) - len(missing) - len(competing) + len(candidates):
        raise ValueError("inconsistent payment coverage certificate")
    return left, missing, competing, candidates


def _graph(values, starts, ends, tolerance_ns):
    """Closed tolerance on printed durations. Start must not follow payment."""
    prior = sorted(starts)
    graph = []
    for value in values:
        row = []
        for j, end in enumerate(ends):
            target = end - value * _MS
            k = bisect_left(prior, target - tolerance_ns)
            if k < len(prior) and prior[k] <= min(end, target + tolerance_ns):
                row.append(j)
        graph.append(row)
    return graph


def _bounds(values, starts, charges, us):
    graph = _graph(values, starts, [t for t, _ in charges], us * 1000)
    assigned, missing, competing, candidates = _matching(graph)

    def locations(indices):
        return [{k: charges[j][1][k] for k in ("call", "line", "visible_from")} for j in sorted(indices)]

    return {
        "tolerance_us": us,
        "individual": len(values) - len(missing),
        "distinct": len(assigned),
        "uncovered_min": len(values) - len(assigned),
        "no_candidate": [i + 1 for i in sorted(missing)],
        "competing_positions": [i + 1 for i in sorted(competing)],
        "competing_entries": locations(candidates),
    }


def _lists(report):
    for i, root in enumerate(report["root_causes"]):
        row = reported_series._series(root.get("evidence"), preserve_order=True)
        if not row:
            continue
        source, values = row
        yield f"root_causes.{i}.{source}", values


def inspect(record, *, window=False):
    """Review one archived response. No grades, hidden data, or command replay."""
    if (
        type(window) is not bool
        or type(record) is not dict
        or grading_feedback.FIELDS.intersection(record)
        or record.get("record_only")
        or type(record.get("num_compactions", 0)) is not int
        or record.get("num_compactions", 0) != 0
    ):
        return None
    report = trajectory.parse_report(record)
    if not report or not (lists := list(_lists(report))):
        return None
    trace = trajectory.review(record)
    params = {}
    events = clock_evidence.reviewed_events(record, trace, params)
    if not events or not (table := clock_evidence._index(record, events, params, canonical=True)):
        return None
    _, single, mixed = table
    rows = single + mixed
    charges = sorted(
        [(t, r) for t, r in rows if r["kind"] == "charge"], key=lambda pair: (pair[1]["call"], pair[1]["line"])
    )
    starts = [t for t, r in rows if r["kind"] in _STARTS]
    # No basis to present an empty side as a measured shortfall. Bound
    # both matching work and the number of coordinates in the result.
    if (
        not charges
        or not starts
        or len(charges) > 4096
        or sum(len(v) for _, v in lists) > 256
        or sum(len(v) ** 2 for _, v in lists) * len(charges) > 2_000_000
    ):
        return None
    if any(r["visible_from"] > trace["turns"] for _, r in rows):
        return None
    return {
        "report_turn": trace["turns"],
        "entries": len(charges),
        "prior_rows": len(starts),
        "mixed_prior_rows": sum(r["kind"] in _STARTS for _, r in mixed),
        "series": [
            {
                "basis": key,
                "count": len(values),
                **(
                    {"window": series_window._inspect(record, events, params, report, key, rows)}
                    if window
                    else {}
                ),
                "bounds": [_bounds(values, starts, charges, t) for t in TOLERANCES_US],
            }
            for key, values in lists
        ],
    }
