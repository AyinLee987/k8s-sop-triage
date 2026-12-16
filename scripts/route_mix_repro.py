"""Reproduce the sensitivity of HTTP recovery to synthetic traffic composition, offline."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import remediate, route_mix, route_snapshot


def _sample(minute, home, cart, *, slow_cart=0, slow_home=True, error=False):
    """One simulated final read. The route projection comes from the same callback."""
    routes = [
        ("/", 503 if error and i == 0 else 200, slow_home and not (error and i == 0)) for i in range(home)
    ]
    routes.extend(("/cart", 200, i < slow_cart) for i in range(cart))
    routes.extend([(remediate.CHECKOUT, 200, False)] * 2)
    records = []
    for i, (path, status, slow) in enumerate(routes):
        row = {
            "timestamp": f"2026-01-01T00:{minute:02}:10.{i:03}Z",
            "message": "request complete",
            "http.req.id": f"private-{minute}-{i}",
            "session": "synthetic-shopper",
            "http.req.path": path,
            "http.req.method": "POST" if path == remediate.CHECKOUT else "GET",
            "http.resp.took_ms": 300 if slow else 10,
            "http.resp.status": status,
        }
        records.append(json.dumps(row))
    reply = SimpleNamespace(ok=True, stdout="\n".join(records))
    tables = []
    stats = remediate.observe(
        SimpleNamespace(_run=lambda *_: reply),
        f"2026-01-01T00:{minute:02}:00Z",
        min_seconds=0,
        max_seconds=0,
        on_sample=lambda *sample: tables.append(route_snapshot.capture(*sample)),
    )
    if len(tables) != 1 or not route_snapshot.validate(stats, tables[0]):
        raise ValueError("missing same-poll projection")
    return stats, tables[0]


def _compare(a, b):
    return route_mix.compare(a[0], b[0], before_routes=a[1], after_routes=b[1])


def run():
    before = _sample(0, 24, 74)
    still_slow = _sample(1, 2, 96)
    moved = _sample(1, 2, 96, slow_home=False, slow_cart=2)
    if still_slow[0] != moved[0]:
        raise ValueError("the two after polls must be indistinguishable from the aggregate")
    cases = {
        "slow_home": _compare(before, still_slow),
        "slow_cart": _compare(before, moved),
        "missing_home": _compare(before, _sample(1, 0, 98)),
        "one_error": _compare(_sample(0, 24, 4, error=True), _sample(1, 2, 26, error=True)),
    }
    for name, gate in (("slow_home", "fail"), ("slow_cart", "pass"), ("missing_home", "unknown")):
        result = cases[name]
        if not result["http"]["after_recovered"] or result["routes"]["slow_gate"] != gate:
            raise ValueError("unexpected sensitivity to route mix")
    partial = cases["one_error"]
    if (
        not partial["http"]["improved"]
        or partial["http"]["after_recovered"]
        or partial["pages"]["GET /"]["rate"] != "more_than_double"
    ):
        raise ValueError("expected a retained partial improvement with a higher page error rate")
    return {"source": "synthetic_frontend_polls", "identical_after_aggregates": True, "cases": cases}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
