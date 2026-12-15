"""Conditional timing bounds for visible product, cart and confirmation pages.

All requests on a page share a single clock offset. A compatible assignment
is not evidence of a particular RPC, or of the cause of any remaining wait.
"""

from __future__ import annotations

from itertools import pairwise

_OTHER = ("view user cart", "order placed")
_LIMIT = 2_000_000
_MAX_STATES = 50_000


class WorkLimit(ValueError):
    """No result was established within the local work budget."""


def interior(front, rec, skew_ns):
    """Use the same cohort for every tested offset, including both extremes."""
    if not rec:
        return []
    earliest = rec[0][0] + skew_ns
    latest = rec[-1][0] - skew_ns
    return [row for row in front if earliest <= row[0] and row[2] <= latest]


def _graph(group, rec, skew):
    # Edge j exists on a closed interval of integer nanosecond offsets.
    # Between changes in the graph, increasing the offset only shortens
    # the post-list interval. The rightmost integer of each cell suffices
    # to minimize every count, even across different feasible assignments.
    points = {skew}
    size = min(5, len({sku for _, ids in rec for sku in ids}))
    graph = []
    for _, entry, end, target in group:
        edges = []
        for j, (time, ids) in enumerate(rec):
            if target in ids or (target == "order placed" and len(ids) < size):
                continue
            low, high = max(-skew, entry - time), min(skew, end - time)
            if low <= high:
                edges.append((1 << j, low, high, end - time))
                if low > -skew:
                    points.add(low - 1)
                points.add(high)
        graph.append((target not in _OTHER, edges))
    return graph, sorted(points)


def _at(graph, offset, threshold, missing, budget):
    """Fold partial one-to-one assignments by active used rows and missing count."""
    choices = [
        [
            (bit, int(product and gap - offset >= threshold))
            for bit, low, high, gap in edges
            if low <= offset <= high
        ]
        for product, edges in graph
    ]
    future = [0] * (len(choices) + 1)
    for i in reversed(range(len(choices))):
        future[i] = future[i + 1] | sum(bit for bit, _ in choices[i])
    limit = len(choices) + 1
    states = {(0, 0): 0}
    for i, offers in enumerate(choices):
        budget -= len(states) * (1 + len(offers))
        if budget < 0:
            raise WorkLimit("partial assignments exceeded work limit")
        updated = {}
        later = future[i + 1]
        for (used, absent), count in states.items():
            if absent < missing:
                key = used & later, absent + 1
                updated[key] = min(updated.get(key, limit), count)
            for bit, cost in offers:
                if not used & bit:
                    key = (used | bit) & later, absent
                    updated[key] = min(updated.get(key, limit), count + cost)
            if len(updated) > _MAX_STATES:
                raise WorkLimit("too many active partial assignments")
        states = updated
    return {absent: value for (_, absent), value in states.items()}, budget


def bound(front, rec, *, skew_ns, threshold_ns, max_missing):
    """For each allowed number of missing lists, return the least number of
    product pages still at least threshold_ns from completion at list logging.
    None means no assignment exists, distinct from a feasible minimum of zero.
    """
    if any(type(x) is not int or x < 0 for x in (skew_ns, threshold_ns, max_missing)):
        raise ValueError("invalid sensitivity settings")
    if len(front) > 96 or len(rec) > 256 or max_missing > 96:
        raise WorkLimit("oversized page or missing-list budget")
    if any(a[0] > b[0] for a, b in pairwise(rec)) or any(
        not start <= entry <= end for start, entry, end, _ in front
    ):
        raise ValueError("inconsistent clocks")
    group = interior(front, rec, skew_ns)
    graph, points = _graph(group, rec, skew_ns)
    budget = _LIMIT - len(points) * sum(len(edges) for _, edges in graph)
    if budget < 0:
        raise WorkLimit("too many clock changes")
    upper = len(group) + 1
    best = [upper] * (max_missing + 1)
    for offset in points:
        values, budget = _at(graph, offset, threshold_ns, max_missing, budget)
        for missing, count in values.items():
            best[missing] = min(best[missing], count)
    for k in range(1, len(best)):
        best[k] = min(best[k - 1], best[k])
    return tuple(None if n == upper else n for n in best)
