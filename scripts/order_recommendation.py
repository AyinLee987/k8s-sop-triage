"""R274. Elapsed time from order confirmation to list logging under all feasible matches."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

from scripts import harness_session as h
from scripts import redecision
from triage import recommendation_delay as d
from triage import recommendation_review as prev
from triage import trajectory
from triage.redecision import require as need

ORDER = "order placed"
MS = 10**6
DOC = Path(__file__).resolve().parents[1] / "docs" / "ORDER_RECOMMENDATION.json"
DIGEST = "221539bbddf9e72b5de6010383c6ed91dbd179e4248069d6a85de7876f26f1ba"


def merge(a, b):
    """Marginal extrema. The optima need not come from one feasible witness."""
    if a is None:
        return b
    if b is None:
        return a
    return tuple(min(x, y) for x, y in zip(a, b, strict=True))


def endpoints(graph, skew):
    points = {-skew, skew}
    for _, edges in graph:
        for _, lo, hi, _ in edges:
            points.update((lo, hi))
            if lo > -skew:
                points.add(lo - 1)
            if hi < skew:
                points.add(hi + 1)
    return sorted(points)


def fixed(front, graph, offset, thresholds, limit, budget):
    choices = [
        [
            (bit, front[i][2] - gap + offset - front[i][1])
            for bit, left, right, gap in edges
            if left <= offset <= right
        ]
        for i, (_, edges) in enumerate(graph)
    ]
    later = [0] * (len(choices) + 1)
    for i in reversed(range(len(choices))):
        later[i] = later[i + 1] | sum(bit for bit, _ in choices[i])
    states = {(0, 0): (0,) * len(thresholds)}
    for i, matched in enumerate(choices):
        order = front[i][-1] == ORDER
        next_states = {}
        budget -= len(states) * (len(matched) + 1)
        if budget < 0:
            raise d.WorkLimit("too many possible partial assignments")
        for (used, misses), vec in states.items():
            for bit, elapsed in [*matched, (0, None)]:
                if bit & used or (not bit and misses == limit):
                    continue
                key = ((used | bit) & later[i + 1], misses + int(bit == 0))
                val = vec
                if order:
                    if elapsed is None:
                        val = (*vec, float("inf"), float("inf"), 0)
                    else:
                        need(elapsed >= 0)
                        vals = list(vec)
                        for m, t in enumerate(thresholds):
                            vals[m] += int(elapsed > t)
                        val = (*vals, elapsed, -elapsed, 1)
                next_states[key] = merge(next_states.get(key), val)
        if len(next_states) > d._MAX_STATES:
            raise d.WorkLimit("too many active states")
        states = next_states
    return states, budget


def unpack(best, k):
    if best is None:
        return None
    orders = []
    for p in range(k, len(best), 3):
        lo, negative_hi, forced = best[p : p + 3]
        orders.append(
            [lo, -negative_hi, not forced] if lo != float("inf") else [None, None, True]
        )
    return {"minimum": list(best[:k]), "orders": orders}


def bounds(group, rec, skew, limit, thresholds):
    need(all(type(v) is int and v >= 0 for v in (skew, limit, *thresholds)))
    if limit > 96 or len(group) > 96 or len(rec) > 256:
        raise d.WorkLimit("too many requests")
    need(d.interior(group, rec, skew) == group)
    need(all(a[0] <= b[0] for a, b in pairwise(rec)))
    need(all(start <= entry <= end for start, entry, end, _ in group))
    graph, _ = d._graph(group, rec, skew)
    points = endpoints(graph, skew)
    budget = d._LIMIT - len(points) * sum(len(edges) for _, edges in graph)
    if budget < 0:
        raise d.WorkLimit("too many offset cells")
    best = [None] * (limit + 1)
    for offset in points:
        states, budget = fixed(group, graph, offset, thresholds, limit, budget)
        for (bits, n), val in states.items():
            need(not bits)
            best[n] = merge(best[n], val)
    for n in range(1, limit + 1):
        best[n] = merge(best[n - 1], best[n])
    return [unpack(x, len(thresholds)) for x in best]


def pages(raw):
    trace = trajectory.review(raw)
    audit = prev.inspect(raw, trace)
    if audit is None:
        return None
    (pair,) = audit["pairs"]
    params = {}
    events = prev.reviewed_events(raw, trace, params)
    pods, version = prev.catalog_scope.observed_images(raw, events, trace["turns"])
    need(version == audit["image_table"])
    found = {}
    for event, body, footer, counts in prev.validated_pages(raw, events, params, pods):
        name = event["service"]
        ref = pair["frontend" if name == "frontend" else "recommendation"]
        i = event["call"]
        if i != ref["call"]:
            continue
        need(params[i]["pod_name"] == pods[name] and name not in found)
        rows = prev._read(body, pods[name], name)
        start = min(t[0] for t in rows)
        end = max(t[2 if name == "frontend" else 0] for t in rows)
        need(
            prev.times_fit(params[i], footer, start, end)
            and counts[1] == ref["shown"]
            and counts[3] == ref["omitted"]
        )
        found[name] = rows
    rec = found[prev._REC]
    group = d.interior(found["frontend"], rec, 100 * MS)
    need(prev._compare(group, rec) == pair["bounds"])
    return pair, group, rec


def compute():
    results = {}
    for case, raw in redecision._records():
        data = pages(raw)
        if data is None:
            continue
        pair, group, rec = data
        n = sum(v[-1] == ORDER for v in group)
        need(pair["order_pages"] == n and n > 0)
        results[case] = {
            "turn": pair["context_from"],
            "calls": [pair[x]["call"] for x in ("frontend", "recommendation")],
            "size": [len(group), len(rec), n],
            "skew": {
                str(k): bounds(group, rec, k * MS, 2, [100 * MS, 180 * MS])
                for k in (0, 20, 100)
            },
        }
    need(set(results) == {"FL04-r2", "FL04-r3"})
    return results


def check():
    rows = h.get(DOC)
    need(h.digest(rows) == DIGEST and compute() == rows)
    return rows
