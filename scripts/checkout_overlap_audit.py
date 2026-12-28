"""Count positively observed overlap. Do not infer its absence from a partial page."""

import csv
import sys
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations

from scripts import empty_cart_interval as cart
from scripts.redecision import _records
from triage import checkout_intervals as c
from triage import clock_evidence as clocks


@dataclass(frozen=True)
class Window:
    start: int
    end: int
    target: int
    pages: frozenset[int]
    selected: int
    request: str


def intersects(one, two):
    return max(one.start, two.start) <= min(one.end, two.end)


def complete(front, filtered, unfiltered=False):
    requests = defaultdict(list)
    for key in front:
        requests[key[0].request].append(key)
    windows = []
    spans = {
        req: (min(x.time for x, _ in items), max(x.time for x, _ in items))
        for req, items in requests.items()
    }
    for req, items in requests.items():
        match = c._one(items, front, c._FRONT, filtered, unfiltered)
        if not match:
            continue
        call, (first, last, end) = match
        if (
            not first.time < last.time <= end.time
            or len({first.session, last.session, end.session}) != 1
            or end.elapsed < 0
            or not c.within_request(first.time, end.time, end.elapsed)
        ):
            continue
        common = set.intersection(*(set(front[key]) for key in items))
        if unfiltered:
            common.difference_update(filtered)
        windows.append(
            Window(first.time, last.time, first.target, frozenset(common), call, req)
        )
    touched = {
        w
        for w in windows
        if any(
            other != w.request and lo <= w.end and hi >= w.start
            for other, (lo, hi) in spans.items()
        )
    }
    return windows, touched


def pairs(windows):
    return [
        (a, b)
        for a, b in combinations(windows, 2)
        if a.target == b.target and a.pages & b.pages and intersects(a, b)
    ]


def earlier_end(w, front):
    """Witness only. An earlier order-placed marker need not prove the entire request is closed."""
    groups = defaultdict(list)
    for (event, _), pages in front.items():
        if event.request != w.request:
            groups[event.request].append((event, set(pages)))
    witness = []
    for values in groups.values():
        if (
            min(x.time for x, _ in values) > w.end
            or max(x.time for x, _ in values) < w.start
        ):
            continue
        seen = {x.marker: x for x, _ in values}
        if (
            len(seen) != len(values)
            or set(seen) not in (set(c._FRONT), set(c._FRONT[1:]))
            or not all(e.target == w.target and w.selected in p for e, p in values)
            or len({x.session for x, _ in values}) != 1
        ):
            return None
        end = seen["order placed"].time
        if not end < w.start <= seen["request complete"].time or (
            "placing order" in seen and seen["placing order"].time >= end
        ):
            return None
        witness.append((w.start - end, "placing order" in seen))
    if len(witness) == 1:
        return witness[0]
    return None


def profile(front, filtered, unfiltered=False):
    windows, broad = complete(front, filtered, unfiltered)
    both = pairs(windows)
    intersecting = {w for p in both for w in p}
    tail = [x for w in broad - intersecting if (x := earlier_end(w, front))]
    return windows, broad, both, intersecting, tail


def contains(windows, a, b):
    if a > b:
        raise ValueError("reversed interval")
    return sum(w.start <= a and b <= w.end for w in windows)


COLUMNS = (
    "run",
    "windows",
    "filtered",
    "omitted",
    "wide",
    "pairs",
    "overlap",
    "earlier",
    "both_markers",
    "return_lead_us",
    "intersection_us",
    "no_filter",
    "no_filter_overlap",
    "discarded",
    "contains",
)


def inspect(k, raw):
    args = {}
    events = c.observation_events(raw, log_args=args)
    if not events:
        raise ValueError("unlinked")
    pages, filtered, discarded = c._observations(raw, events)
    front = pages["frontend"]
    meta = {
        e["call"]: cs[3]
        for e, _, _, cs, _ in clocks._pages(raw, events, args)
        if e["service"] == "frontend"
    }
    windows, broad, both, paired, tail = profile(front, filtered)
    plain, _, _, untouched, _ = profile(front, filtered, True)
    for subset, flag in ((windows, False), (plain, True)):
        old = c.analyze(raw, unfiltered_only=flag)
        if len(subset) != len(old["samples"]) or (
            not flag
            and len(broad)
            != sum(s.get("unresolved") == "frontend_overlap" for s in old["samples"])
        ):
            raise ValueError("original comparison shifted")
    points = cart.TARGETS.get(k, ("", 0, ()))[2]
    count = ""
    if points:
        turn = sum(
            m["role"] == "assistant" for m in cart.holmes_io.evidence_history(raw)
        )
        markers, _ = cart.read(raw, turn)
        count = contains(
            windows, *(cart.choose(markers, *point).ns for point in points)
        )
    return (
        k,
        len(windows),
        sum(w.selected in filtered for w in windows),
        sum(meta[w.selected] > 0 for w in windows),
        len(broad),
        len(both),
        len(paired),
        len(tail),
        sum(bool(b) for _, b in tail),
        "|".join(str(round(ns / 1000)) for ns, _ in sorted(tail)),
        "|".join(
            str(round(d / 1000))
            for d in sorted(min(a.end, b.end) - max(a.start, b.start) for a, b in both)
        ),
        len(plain),
        len(untouched),
        len(discarded),
        count,
    )


def emit():
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(sorted(inspect(k, raw) for k, raw in _records()))


if __name__ == "__main__":
    emit()
