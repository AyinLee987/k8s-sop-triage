"""Synthetic, matched sources for testing the cost of surfacing a hidden conflicting status.

No selectors, reviewers or expected decisions construct these records. Only the
evaluator receives the pair metadata. Even an exact field match except for the
status indicates conflicting observations, not proof of a single real request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

from experiments.log_sample import report_cases

DONORS = ("ordinary", "slow", "checkout", "multiple", "single")
CONTEXTS = ("same", "pod", "path", "time", "session")
LINES = (4, 9, 10, 27)


@dataclass(frozen=True, slots=True)
class Pair:
    """Line is one-based on the second returned page, regardless of archive order.

    same compares the conflicting 200 with the first page's 500, including Pod.
    The other contexts probe identifier reuse and should be counted separately.
    """

    key: str
    control: dict = field(repr=False)
    conflict: dict = field(repr=False)
    same: bool
    donor: str
    line: int
    reverse: bool


def _second(ok, donor):
    ordinary = {**ok, "http.req.id": "qD000"}
    slow = {**ordinary, "http.resp.took_ms": 512}
    checkout = {**ordinary, "http.req.method": "POST", "http.req.path": "/cart/checkout"}
    row = {"slow": slow, "checkout": checkout}.get(donor, ordinary)
    page = {1: row}
    if donor != "single":
        page[30] = row
    if donor == "multiple":
        # Both protected requests have spare copies in the source, but these
        # copies may be absent from the reader's screen.
        long = {**slow, "http.req.id": "qSlow", "http.resp.took_ms": 610}
        order = {**checkout, "http.req.id": "qPaid"}
        page.update({2: long, 28: long, 3: order, 29: order})
    return page


def pairs() -> tuple[Pair, ...]:
    """Return 200 independent pairs. Give each selector just one raw record at a time."""
    error, done = report_cases._pair("qA000")
    ok = {**done, "http.resp.status": 200}
    changes = {
        "path": {"http.req.path": "/cart"},
        "time": {"timestamp": "2026-01-02T14:01:12.042Z"},
        "session": {"session": "user-browser"},
    }
    first = {36: error, 37: done}
    claim = dict(report_cases._CLAIMS)["paired_errors"]
    result = []
    for donor, context, line, reverse in product(DONORS, CONTEXTS, LINES, (False, True)):
        page = _second(ok, donor)
        challenge = {**ok, **changes.get(context, {})}
        control, conflict = (
            report_cases._record(first, {**page, line: item}, claim, specific=context == "pod", reverse=reverse)
            for item in (page[1], challenge)
        )
        order = "reverse" if reverse else "forward"
        key = f"{donor}.{context}.{line}.{order}"
        result.append(Pair(key, control, conflict, context == "same", donor, line, reverse))
    return tuple(result)
