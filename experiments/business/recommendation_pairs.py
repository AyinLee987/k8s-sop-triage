"""Compare three ways of assigning a synchronous catalog call to a recommendation.

Each experiment has exactly two requests and two successful ListProducts calls.
All times use one process's monotonic clock. The timing-only baselines receive
only unlabeled interval endpoints. Trial identities are used solely in scoring.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import permutations

from .recommendation_intervals import CHILD, PARENT, Span, split


@dataclass(frozen=True)
class Receipt:
    """Ground truth relates each independently tagged invocation to its catalog receipt."""

    handler: str
    client: str
    injected: tuple[bool, bool]
    catalog_enter: int
    catalog_leave: int


@dataclass(frozen=True)
class Capture:
    handlers: tuple[Span, Span]
    clients: tuple[Span, Span]
    truth: tuple[Receipt, Receipt]


def _time_only(handlers, clients):
    """A greedy assignment need not be one-to-one. Retain its duplicate claims."""
    choices = [[i for i, (a, b) in enumerate(clients) if start <= a <= b <= log] for start, log in handlers]
    latest = []
    for options in choices:
        best = max((clients[i][1] for i in options), default=None)
        winners = [i for i in options if clients[i][1] == best]
        latest.append(winners[0] if len(winners) == 1 else None)
    feasible = [
        order
        for order in permutations(range(2))
        if all(i in allowed for i, allowed in zip(order, choices, strict=True))
    ]
    return tuple(latest), feasible


def assignments(handlers, clients):
    if len(handlers) != 2 or len(clients) != 2:
        raise ValueError("incomplete pair")
    for s in (*handlers, *clients):
        if (
            s.success is not True
            or not all(type(t) is int and 0 <= t < 2**63 for t in (s.start_us, s.end_us))
            or s.start_us > s.end_us
        ):
            raise ValueError("invalid span")
    if (
        len({s.process for s in (*handlers, *clients)}) != 1
        or len({s.span for s in (*handlers, *clients)}) != 4
        or any(
            s.method != PARENT or type(s.marker_us) is not int or not s.start_us <= s.marker_us <= s.end_us
            for s in handlers
        )
        or any(s.method != CHILD or s.marker_us is not None for s in clients)
    ):
        raise ValueError("unusable observations")
    latest, options = _time_only(
        tuple((h.start_us, h.marker_us) for h in handlers),
        tuple((c.start_us, c.end_us) for c in clients),
    )
    linked = []
    for h in handlers:
        if split(h, clients) is None:
            linked.append(None)
        else:
            linked.append(next(i for i, c in enumerate(clients) if c.trace == h.trace and c.parent == h.span))
    return len(options), {
        "latest": latest,
        "unique": options[0] if len(options) == 1 else (None, None),
        "parent": tuple(linked),
    }


def _long(duration):
    if duration < 0:
        raise ValueError("negative duration")
    if duration < 40_000:
        return False
    if duration >= 80_000:
        return True
    return None


def _score(capture):
    hs, cs = capture.handlers, capture.clients
    count, matches = assignments(hs, cs)
    truth = {r.handler: r for r in capture.truth}
    if (
        not count
        or len(capture.truth) != 2
        or set(truth) != {h.span for h in hs}
        or {r.client for r in capture.truth} != {c.span for c in cs}
    ):
        raise ValueError("unverified request pair")
    for h in hs:
        r = truth[h.span]
        c = next(c for c in cs if c.span == r.client)
        if not (
            h.start_us <= c.start_us <= r.catalog_enter <= r.catalog_leave <= c.end_us <= h.marker_us
            and len(r.injected) == 2
            and all(type(b) is bool for b in r.injected)
        ):
            raise ValueError("catalog receipt outside synchronous invocation")
    scores = {}
    for method, indices in matches.items():
        totals = Counter()
        totals["duplicate_pairs"] = int(indices[0] is not None and indices[0] == indices[1])
        for h, i in zip(hs, indices, strict=True):
            if i is None:
                totals["unassigned"] += 1
                continue
            c = cs[i]
            r = truth[h.span]
            mismatch = c.span != r.client
            totals["wrong_pair"] += int(mismatch)
            inside = c.end_us - c.start_us
            outside = h.marker_us - h.start_us - inside
            estimate = _long(inside), _long(outside)
            if None in estimate:
                totals["gray"] += 1
            elif estimate != r.injected:
                totals["wrong_zone"] += 1
            else:
                totals["correct_zone"] += 1
                totals["correct_both"] += int(not mismatch)
        scores[method] = totals
    return count, scores


def summarize(captures):
    """Keep all valid pairs, including gray durations and non-overlapping requests."""
    fields = (
        "correct_zone",
        "wrong_zone",
        "gray",
        "unassigned",
        "wrong_pair",
        "duplicate_pairs",
        "correct_both",
    )
    totals = {key: Counter() for key in ("latest", "unique", "parent")}
    ambiguous = {key: Counter() for key in totals}
    n = overlap = 0
    post = []
    for cap in captures:
        count, scores = _score(cap)
        n += int(count == 2)
        overlap += int(max(h.start_us for h in cap.handlers) < min(h.marker_us for h in cap.handlers))
        post.extend(h.end_us - h.marker_us for h in cap.handlers)
        for key, counts in scores.items():
            totals[key].update(counts)
            if count == 2:
                ambiguous[key].update(counts)

    def table(group):
        return {name: {field: counts[field] for field in fields} for name, counts in group.items()}

    return {
        "pairs": len(captures),
        "requests": len(post),
        "overlapping_pairs": overlap,
        "unique_pairs": len(captures) - n,
        "ambiguous_pairs": n,
        "after_log_us": [min(post), max(post)],
        "all": table(totals),
        "ambiguous_only": table(ambiguous),
    }
