"""A local control for the interval BEFORE a recommendation list is printed.

Only the pinned Python method runs. The recommendations, RPC and logger use
in-memory fixtures with a single virtual monotonic clock in the caller.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

from . import recommendation_log

PARENT = "hipstershop.RecommendationService/ListRecommendations"
CHILD = "hipstershop.ProductCatalogService/ListProducts"


@dataclass(frozen=True)
class Span:
    process: str
    trace: str
    span: str
    parent: str | None
    method: str
    start_us: int
    end_us: int
    marker_us: int | None = None
    success: bool = True


@dataclass(frozen=True)
class Intervals:
    before_client_us: int
    client_us: int
    after_client_to_log_us: int
    after_log_us: int


def split(handler: Span, clients: tuple[Span, ...]) -> Intervals | None:
    """Accept one complete, direct synchronous client interval in the handler's process.

    The caller supplies the raw client observations, without joining on list
    contents, durations or sample order. No server or network inference.
    """
    if type(handler) is not Span or handler.method != PARENT or handler.success is not True:
        return None
    if not all(
        type(s) is str and s and s == s.strip() for s in (handler.process, handler.trace, handler.span)
    ):
        return None
    if handler.parent is not None and (
        type(handler.parent) is not str
        or not handler.parent
        or handler.parent.strip() != handler.parent
        or handler.parent == handler.span
    ):
        return None
    if type(clients) is not tuple or not all(type(c) is Span for c in clients):
        return None
    matches = [c for c in clients if c.trace == handler.trace and c.parent == handler.span]
    if len(matches) != 1:
        return None
    child = matches[0]
    if (
        child.process != handler.process
        or child.method != CHILD
        or child.success is not True
        or child.marker_us is not None
        or type(child.span) is not str
        or not child.span
        or child.span != child.span.strip()
        or child.span in (handler.span, handler.parent)
        or any(c.trace == handler.trace and c.span == handler.span for c in clients)
        or sum(c.trace == child.trace and c.span == child.span for c in clients) != 1
    ):
        return None
    start, left, right, marker, end = (
        handler.start_us,
        child.start_us,
        child.end_us,
        handler.marker_us,
        handler.end_us,
    )
    if not all(type(t) is int and 0 <= t < 2**63 for t in (start, left, right, marker, end)):
        return None
    if not start <= left <= right <= marker <= end:
        return None
    return Intervals(left - start, right - left, marker - right, end - marker)


@dataclass(frozen=True)
class Reading:
    handler: Span
    client: Span
    log: str
    returned: int

    def ordinary(self):
        h = self.handler
        return h.end_us - h.start_us, h.marker_us - h.start_us, self.log, self.returned


def _capture(code, key, inside, selection, response):
    # Positive fixture overhead on each interval, identical across interventions.
    # The collector only sees the boundaries actually visited by the method.
    now = 1_000_000
    times = {}

    def tick(event):
        nonlocal now
        if event == "client_start":
            now += 350
        elif event == "client_end":
            now += 1800 + inside
        elif event == "selection":
            now += 530 + selection
        elif event == "response":
            now += 320 + response
        if event in ("start", "client_start", "client_end", "marker", "end"):
            if event in times:
                raise ValueError("duplicate observed boundary")
            times[event] = now

    products = [f"DEMO{i:06d}" for i in range(9)]
    line, count = recommendation_log._trial(code, products, products[:1], tick=tick)
    if list(times) != ["start", "client_start", "client_end", "marker", "end"]:
        raise ValueError("unexpected method boundaries")
    return Reading(
        Span("local", key, "handler", None, PARENT, times["start"], times["end"], times["marker"]),
        Span("local", key, "call", "handler", CHILD, times["client_start"], times["client_end"]),
        line,
        count,
    )


def _marginals(rows):
    return (
        sorted(r.ordinary() for r in rows),
        sorted(r.client.end_us - r.client.start_us for r in rows),
    )


def _extra(row, clients, base):
    value = split(row.handler, clients)
    if not value or value.before_client_us != base.before_client_us:
        raise ValueError("missing or incompatible local intervals")
    return (
        value.client_us - base.client_us,
        value.after_client_to_log_us - base.after_client_to_log_us,
        value.after_log_us - base.after_log_us,
    )


def run(source: Path):
    code = recommendation_log._load(source.resolve())
    plan = {"normal": (0, 0, 0)}
    for total in (200_000, 400_000):
        plan.update(
            {
                f"client_{total}": (total, 0, 0),
                f"selection_{total}": (0, total, 0),
                f"both_{total}": (total // 2, total // 2, 0),
                f"response_{total}": (0, 0, total),
            }
        )
    cases = {k: _capture(code, str(i), *v) for i, (k, v) in enumerate(plan.items())}
    rows = list(cases.values())
    clients = tuple(r.client for r in rows)
    normal = cases["normal"]
    base = split(normal.handler, clients)
    if not base or len({(r.log, r.returned) for r in rows}) != 1:
        raise ValueError("control or service outcome changed")
    output = []
    for name, row in cases.items():
        total, marker, _, _ = row.ordinary()
        measured = _extra(row, clients, base)
        if measured != plan[name] or _extra(row, clients[::-1], base) != measured:
            raise ValueError("elapsed intervals differ from independent schedule")
        output.append({"case": name, "handler_us": total, "marker_us": marker, "added_us": measured})

    for size in (200_000, 400_000):
        indistinguishable = {cases[f"{k}_{size}"].ordinary() for k in ("client", "selection", "both")}
        if len(indistinguishable) != 1 or cases[f"response_{size}"].ordinary() in indistinguishable:
            raise ValueError("expected one collision before logging and a separate control after it")

    a = [cases["client_200000"], cases["selection_400000"]]
    b = [cases["selection_200000"], cases["both_400000"]]
    if _marginals(a) != _marginals(b):
        raise ValueError("unpaired views differ")
    pairings = [[_extra(r, clients, base)[0] for r in group] for group in (a, b)]
    if pairings[0] == pairings[1]:
        raise ValueError("paired observations do not distinguish the two cohorts")
    return {
        "revision": recommendation_log.REVISION,
        "clock": "virtual_local_us",
        "added_us_fields": ["inside_client", "after_client_to_log", "after_log"],
        "cases": output,
        "distinct_ordinary": len({r.ordinary() for r in rows}),
        "distinct_paired": len({split(r.handler, clients) for r in rows}),
        "same_marginals_added_client_us": pairings,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), separators=(",", ":")))


if __name__ == "__main__":
    main()
