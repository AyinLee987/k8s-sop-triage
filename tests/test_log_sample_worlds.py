"""Fixture contracts only. Policies must never receive these checks or the poll."""

import json
from collections import Counter, defaultdict
from types import SimpleNamespace
from uuid import UUID

from experiments.log_sample.worlds import fixtures
from scripts.log_window_repro import BASE
from triage import remediate
from triage.request_sample import completions


def _truth(rows):
    slow = [r for r in rows if r["http.resp.took_ms"] >= 180]
    assert slow
    return all(r["http.req.path"] == remediate.CHECKOUT for r in slow)


def _lines(rows):
    return "\n".join(json.dumps(r) for r in rows)


def test_fresh_coherent_fixtures_without_labels_or_future_rows():
    worlds = fixtures()
    assert len(worlds) >= 10 and worlds == fixtures()
    ids = set()
    for world in worlds.values():
        assert set(world) == {"poll", "stream", "seconds", "delay", "limit"}
        assert all(type(world[k]) is int for k in ("seconds", "delay", "limit"))
        assert world["delay"] >= 0 and min(world["seconds"], world["limit"]) > 0
        query = (world["seconds"] + world["delay"]) * 1000
        poll = world["poll"]
        stamps, rows = zip(*world["stream"])
        assert list(stamps) == sorted(stamps)
        assert all(type(t) is int and t <= query for t in stamps)
        assert [row for t, row in world["stream"] if t >= 0][: len(poll)] == poll
        parsed = list(completions(_lines(rows)))
        assert len(parsed) == len(rows)
        for row, (request, item) in zip(rows, parsed):
            assert set(row) == {
                "message",
                "timestamp",
                "session",
                "http.req.id",
                "http.req.method",
                "http.req.path",
                "http.resp.status",
                "http.resp.took_ms",
            }
            assert request == row["http.req.id"] and item
            assert UUID(request).version == UUID(item.session).version == 4
            assert item.end <= int(BASE.timestamp()) * 10**9 + query * 10**6
        current = {r["http.req.id"] for r in poll}
        assert len(current) == len(poll) and not ids.intersection(current)
        ids.update(current)
        observed, *problems = remediate._window(_lines(poll))
        assert not any(problems) and len(observed) == len(poll)
        assert _truth(poll) == all(
            r.path == remediate.CHECKOUT for r in observed if r.took_ms >= 180
        )
    key = next(iter(worlds))
    worlds[key]["poll"][0].clear()
    assert all(row for _, row in worlds[key]["stream"])
    assert fixtures()[key]["poll"][0]


def test_opposite_truths_share_public_counts_ranks_and_query_budget():
    matched = defaultdict(set)
    for world in fixtures().values():
        poll = world["poll"]
        result = SimpleNamespace(ok=True, stdout=_lines(poll))
        fake = SimpleNamespace(_run=lambda *_args, data=result: data)
        stats = remediate.observe(
            fake,
            "synthetic",
            min_seconds=world["seconds"],
            max_seconds=world["seconds"],
            sleep=lambda _: None,
        )
        assert "observation_error" not in stats
        current = remediate.describe(stats, checkout=True)
        orders = sorted(
            r["http.resp.took_ms"]
            for r in poll
            if r["http.req.path"] == remediate.CHECKOUT
        )
        historical = remediate.describe(
            stats | {"checkout_p50_ms": orders[len(orders) // 2]}, checkout=True
        )
        key = current, historical, world["delay"], world["limit"]
        matched[key].add(_truth(poll))
    assert len(matched) >= 5
    assert all(truths == {True, False} for truths in matched.values())


def test_simple_fixed_window_can_err_both_ways_even_when_it_shows_slow_requests():
    for capped in (False, True):
        wrong = set()
        for world in fixtures().values():
            shown = [
                row for t, row in world["stream"] if 0 <= t <= world["seconds"] * 1000
            ]
            if capped:
                shown = shown[-world["limit"] :]
            if any(row["http.resp.took_ms"] >= 180 for row in shown):
                answer = _truth(shown)
                if answer != _truth(world["poll"]):
                    wrong.add(answer)
        assert wrong == {True, False}


def test_nontrivial_paging_clock_identity_and_route_controls():
    features, slow_routes = set(), set()
    for world in fixtures().values():
        limit = world["limit"]
        end = world["seconds"] * 1000
        by_id = {}
        per_second = Counter()
        for t, row in world["stream"]:
            old = by_id.setdefault(row["http.req.id"], row)
            if old is not row:
                features.add("repeat" if old == row else "conflict")
            if 0 <= t <= end:
                per_second[t // 1000] += 1
        if max(per_second.values()) > limit:
            features.add("burst")
        if sum(t > end for t, _ in world["stream"]) > limit:
            features.add("tail")
        for row in world["poll"]:
            if (
                row["http.resp.status"] >= 500
                and row["http.req.path"] == remediate.CHECKOUT
            ):
                features.add("failed")
            if (
                row["http.resp.took_ms"] >= 180
                and row["http.req.path"] != remediate.CHECKOUT
            ):
                slow_routes.add((row["http.req.method"], row["http.req.path"]))
                if row["http.resp.took_ms"] == 180:
                    features.add("threshold")
        fixed = [row for t, row in world["stream"] if 0 <= t <= end]
        if any(row not in fixed for row in world["poll"]):
            features.add("fixed_miss")
        if any(row not in world["poll"] for row in fixed):
            features.add("fixed_extra")
    assert len(slow_routes) >= 2
    assert features == {
        "burst",
        "tail",
        "failed",
        "threshold",
        "repeat",
        "conflict",
        "fixed_miss",
        "fixed_extra",
    }
