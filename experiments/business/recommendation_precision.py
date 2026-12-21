"""Replay the same complete loopback captures at several clock granularities.

All endpoints, including independent receipts, share the same clock offset.
Offsets are sensitivity checks on one batch, never new requests.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from itertools import pairwise

from . import recommendation_pairs as pairs


def _times(cap):
    for span in (*cap.handlers, *cap.clients):
        yield span.start_us
        yield span.end_us
        if span.marker_us is not None:
            yield span.marker_us
    for r in cap.truth:
        yield r.catalog_enter
        yield r.catalog_leave


def _phases(captures, q):
    # floor((t+offset)/q) changes at exactly (-t) mod q in a single period.
    cuts = {0, q}
    for cap in captures:
        cuts.update((-t) % q for t in _times(cap))
    for start, end in pairwise(sorted(cuts)):
        yield start, end - start


def _quantize(cap, q, offset):
    def floor(t):
        return ((t + offset) // q) * q

    def rounded(s):
        return replace(
            s,
            start_us=floor(s.start_us),
            end_us=floor(s.end_us),
            marker_us=None if s.marker_us is None else floor(s.marker_us),
        )

    return pairs.Capture(
        tuple(rounded(h) for h in cap.handlers),
        tuple(rounded(c) for c in cap.clients),
        tuple(
            replace(r, catalog_enter=floor(r.catalog_enter), catalog_leave=floor(r.catalog_leave))
            for r in cap.truth
        ),
    )


def _options(cap):
    _, options = pairs._time_only(
        tuple((h.start_us, h.marker_us) for h in cap.handlers),
        tuple((c.start_us, c.end_us) for c in cap.clients),
    )
    return set(options)


def _zones(cap):
    # Compare durations for the *same verified pair* even if time-only lookup abstains.
    clients = {c.span: c for c in cap.clients}
    truth = {r.handler: r.client for r in cap.truth}
    zones = []
    for h in cap.handlers:
        c = clients[truth[h.span]]
        inside = c.end_us - c.start_us
        zones.append((pairs._long(inside), pairs._long(h.marker_us - h.start_us - inside)))
    return zones


def _verify(captures):
    if not captures:
        raise ValueError("missing original observations")
    for cap in captures:
        if any(type(t) is not int or not 0 <= t < 2**63 - 31250 for t in _times(cap)):
            raise ValueError("unsupported original clock")
        _, scores = pairs._score(cap)
        parent = scores["parent"]
        if parent["wrong_pair"] or parent["unassigned"]:
            raise ValueError("direct parents disagree with independent receipts")


def _batch(captures, q, offset):
    counts = Counter()
    for raw in captures:
        cap = _quantize(raw, q, offset)
        if not _options(raw) <= _options(cap):
            raise ValueError("monotone projection erased a feasible assignment")
        _, scores = pairs._score(cap)
        unique = scores["unique"]
        if unique["wrong_pair"] or scores["parent"]["wrong_pair"] or scores["parent"]["unassigned"]:
            raise ValueError("inconsistent assignment under clock projection")
        counts["unique_assigned"] += 2 - unique["unassigned"]
        last = scores["latest"]
        counts["latest_wrong_pair"] += last["wrong_pair"]
        counts["latest_tie"] += last["unassigned"]
        counts["latest_duplicate_pairs"] += last["duplicate_pairs"]
        counts["latest_wrong_zone"] += last["wrong_zone"]
        counts["latest_gray"] += last["gray"]
        counts["linked_wrong_zone"] += scores["parent"]["wrong_zone"]
        counts["linked_gray"] += scores["parent"]["gray"]
        counts["linked_zone_changed"] += sum(a != b for a, b in zip(_zones(raw), _zones(cap), strict=True))
    return counts


def _sweep(captures, q):
    totals = Counter()
    low = {}
    high = {}
    weight = 0
    for offset, n in _phases(captures, q):
        weight += n
        for key, value in _batch(captures, q, offset).items():
            totals[key] += value * n
            low[key] = min(low.get(key, value), value)
            high[key] = max(high.get(key, value), value)
    if weight != q:
        raise ValueError("incomplete offset period")
    return {
        "tick_us": q,
        "counts": {
            k: {"min": low[k], "max": high[k], "offset_sum": v, "mean": round(v / q, 4)}
            for k, v in totals.items()
        },
    }


def compare(captures):
    captures = tuple(captures)
    _verify(captures)
    return [_sweep(captures, q) for q in (1, 1000, 15625)]
