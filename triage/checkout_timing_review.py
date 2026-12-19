"""Read-only review of a complete, single-Pod frontend timing ledger.

The caller supplies only the three local event kinds in display order, from
one trusted page. Do not use to link services or infer causality. Times are
exact integer microseconds. Reject incomplete populations and unclear ranks.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from triage import checkout_intervals as timing
from triage.redecision import require


@dataclass(frozen=True)
class Evidence:
    """Row numbers only, without request IDs, sessions, timestamps or log lines."""

    rows: tuple[tuple[int, int, int], ...]
    cutoff_us: int

    @property
    def median_us(self):
        return _middle(self.rows)

    def expected(self):
        return {"median_us": self.median_us, "investigate": self.median_us >= self.cutoff_us}


def _middle(rows):
    return sorted(v for _, _, v in rows)[len(rows) // 2]


def prepare(events, *, cutoff_us):
    """Bind a supplied same-source, successful checkout cohort before reading a claim.

    The host owns origin, timebase, page completeness and the cutoff definition.
    """
    require(type(cutoff_us) is int and cutoff_us > 0 and type(events) is list and events)
    groups = defaultdict(list)
    last = -1
    for pos, line in enumerate(events, 1):
        require(type(line) is dict)
        event = timing._event(line, "frontend", 1)
        require(event and event.marker in timing._FRONT and event.time >= last and event.time % 1000 == 0)
        last = event.time
        groups[event.request].append((pos, event))
    rows = []
    for group in groups.values():
        require(tuple(r.marker for _, r in group) == timing._FRONT)
        (a, start), (b, end), (_, done) = group
        require(start.session == end.session == done.session and start.time < end.time)
        require(done.elapsed >= 0 and timing.within_request(start.time, done.time, done.elapsed))
        rows.append((a, b, (end.time - start.time) // 1000))
    require(len(rows) % 2 == 1)
    return Evidence(tuple(rows), cutoff_us)


def _table(rows):
    require(type(rows) is list)
    entries = {}
    for row in rows:
        require(type(row) is list and len(row) == 3 and all(type(v) is int for v in row))
        a, b, gap = row
        require(a > 0 and b > 0 and a not in entries)
        entries[a] = (b, gap)
    return entries


def _measure(evidence, table, report):
    require(table.keys() == {a for a, _, _ in evidence.rows})
    require(type(report) is dict and set(report) == {"median_us", "investigate"})
    reported_us = report["median_us"]
    act = report["investigate"]
    require(type(reported_us) is int and type(act) is bool)
    broken = []
    for start, end, gap in evidence.rows:
        selected, value = table[start]
        # A mispaired duration depends on the wrong end. Attribute this to
        # pairing, even when the reported duration also differs.
        if selected != end:
            broken.append(f"end:{start}")
        elif value != gap:
            broken.append(f"us:{start}")
    own = sorted(item[1] for item in table.values())[len(table) // 2]
    median_ok = own == reported_us
    decision_ok = act == (reported_us >= evidence.cutoff_us)
    first = broken or (["median_us"] if not median_ok else ["investigate"] if not decision_ok else [])
    return {
        "first": first,
        "rows_wrong": len(broken),
        "median_given_rows": median_ok,
        "action_given_median": decision_ok,
        "median_correct": reported_us == evidence.median_us,
        "action_correct": act == evidence.expected()["investigate"],
        "ok": not first,
    }


def evaluate(evidence, rows, report, review):
    """Compare the first public location set with explicit repairs. No prose guessing."""
    try:
        table = _table(rows)
        before = _measure(evidence, table, report)
    except (TypeError, ValueError):
        return {"state": "unreadable_draft"}
    try:
        require(type(review) is dict and set(review) == {"first", "replace", "report"})
        cited = review["first"]
        require(type(cited) is list and all(type(k) is str for k in cited) and len(set(cited)) == len(cited))
        allowed = {"median_us", "investigate"} | {f"{k}:{i}" for i in table for k in ("end", "us")}
        require(set(cited) <= allowed)
        changes = _table(review["replace"])
        require(changes.keys() <= table.keys())
        replacement = review["report"] if review["report"] is not None else report
        revised = table | changes
        after = _measure(evidence, revised, replacement)
    except (TypeError, ValueError):
        return {"state": "unreadable_review", "before": before}
    target = set(before["first"])
    hits = target.intersection(cited)
    located = bool(target) and target == set(cited)
    return {
        "state": "checked",
        "before": before,
        "after": after,
        "hits": len(hits),
        "missed": len(target - hits),
        "extra": len(set(cited) - target),
        "located": located,
        "repaired": not before["ok"] and after["ok"],
        "located_and_repaired": located and after["ok"],
        "regressed": before["ok"] and not after["ok"],
        "new_row_errors": sum(revised[s] != (e, v) and table[s] == (e, v) for s, e, v in evidence.rows),
    }
