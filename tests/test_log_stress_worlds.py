"""Property checks on synthetic input only. No deployed tool or query policy."""

import json
import re
from collections import Counter
from datetime import datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from experiments.log_sample.stress_worlds import fixtures
from scripts.log_window_repro import BASE
from triage import remediate, request_sample

_ID = "http.req.id"
_DURATION = "http.resp.took_ms"


def _body(rows):
    return "\n".join(map(json.dumps, rows))


def _monitor(world):
    # Repeat the same in-memory poll until the monitor's simulated wait ends.
    data = _body(world["poll"])
    response = SimpleNamespace(ok=True, stdout=data)
    fake = SimpleNamespace(_run=lambda *_: response)
    return remediate.observe(
        fake,
        BASE.isoformat(),
        min_seconds=world["seconds"],
        max_seconds=world["seconds"],
        sleep=lambda _: None,
    )


def _orders_only(rows):
    slow = [row for row in rows if row[_DURATION] >= 180]
    assert slow
    return all(row["http.req.path"] == remediate.CHECKOUT for row in slow)


def _same_except_duration(a, b):
    assert {**a, _DURATION: b[_DURATION]} == b
    return a[_DURATION] != b[_DURATION]


def _check_pair(left, right):
    assert left.keys() == right.keys() == {"poll", "stream", "seconds", "delay", "limit"}
    for key, minimum in (("seconds", 1), ("delay", 0), ("limit", 1)):
        assert type(left[key]) is int and left[key] == right[key] >= minimum
    obs = _monitor(left)
    assert obs == _monitor(right)
    assert obs["seconds"] == left["seconds"]
    assert 300 <= obs["requests"] == len(left["poll"]) <= 480
    assert 10 <= obs["checkout_attempts"] <= 25
    assert obs["invalid_requests"] == obs["duplicate_requests"] == 0
    assert _orders_only(left["poll"]) != _orders_only(right["poll"])
    changes = {}
    for a, b in zip(left["poll"], right["poll"], strict=True):
        if _same_except_duration(a, b):
            changes[a[_ID]] = (a[_DURATION], b[_DURATION])
    assert len(changes) == 2
    first, second = changes.values()
    assert first == second[::-1] and min(first) < 180 <= max(first)
    for (t, a), (s, b) in zip(left["stream"], right["stream"], strict=True):
        assert t == s
        assert _same_except_duration(a, b) == (a[_ID] in changes)
        if a[_ID] in changes:
            assert changes[a[_ID]] == (a[_DURATION], b[_DURATION])


def test_thirty_two_pairs_preserve_the_actual_monitor_but_reverse_the_answer():
    worlds = fixtures(seed=194, pairs=32)
    assert len(worlds) == 64
    it = iter(worlds.values())
    for left, right in zip(it, it, strict=True):
        _check_pair(left, right)


def test_default_streams_cover_distinct_sources_of_uncertainty():
    worlds = fixtures()
    assert len(worlds) == 16
    assert len({w["limit"] for w in worlds.values()}) >= 4
    assert len({w["delay"] for w in worlds.values()}) >= 4
    effects = set()
    for key, world in worlds.items():
        assert re.fullmatch("[a-f0-9]{24}", key)
        poll = {r[_ID]: r for r in world["poll"]}
        assert len(poll) == len(world["poll"])
        stop = world["seconds"] * 1000
        times = [at for at, _ in world["stream"]]
        assert all(type(at) is int for at in times)
        assert times == sorted(times)
        assert max(times) <= stop + 1000 * world["delay"]
        rows = [*world["poll"], *(row for _, row in world["stream"])]
        parsed = request_sample.completions(_body(rows))
        for (req, completion), row in zip(parsed, rows, strict=True):
            assert UUID(req).version == 4 and req == row[_ID]
            assert UUID(completion.session).version == 4
            assert request_sample.category(completion)
        counts = Counter(row[_ID] for _, row in world["stream"] if row == poll.get(row[_ID]))
        if poll.keys() - {row[_ID] for _, row in world["stream"]}:
            effects.add("loss")
        for at, row in world["stream"]:
            if at < 0:
                effects.add("history")
            if at >= stop:
                effects.add("future")
            original = poll.get(row[_ID])
            if original:
                assert 0 <= at < stop
                if counts[row[_ID]] > 1 and row == original:
                    effects.add("duplicate_id")
                if row != original:
                    effects.add("mismatch")
            stamp = datetime.fromisoformat(row["timestamp"])
            ms = round((stamp - BASE).total_seconds() * 1000)
            effects.add("early" if ms < at else "late" if ms > at else "aligned")
    assert effects == {"loss", "history", "future", "duplicate_id", "mismatch", "early", "late", "aligned"}
    it = iter(worlds.values())
    assert {a["stream"] == b["stream"] for a, b in zip(it, it, strict=True)} == {True, False}


def test_pair_replay_is_prefix_stable_and_rows_are_independent():
    small = fixtures(seed=17, pairs=2)
    assert list(small.items()) == list(fixtures(seed=17, pairs=4).items())[:4]
    assert small != fixtures(seed=18, pairs=2)
    all_rows = [row for w in small.values() for row in w["poll"]]
    all_rows.extend(row for w in small.values() for _, row in w["stream"])
    assert len(set(map(id, all_rows))) == len(all_rows)


@pytest.mark.parametrize("pairs", [0, -1, 2.5, True])
def test_invalid_pair_counts(pairs):
    with pytest.raises(ValueError, match="pairs"):
        fixtures(pairs=pairs)


@pytest.mark.parametrize(("seed", "pairs", "affected"), [(271828, 32, 3), (314159, 64, 2)])
def test_same_seeds_preserve_routes_counts_arrivals_and_relative_replay_order(seed, pairs, affected):
    old, new = fixtures(seed, pairs, original=True), fixtures(seed, pairs)
    assert list(old) == list(new)
    status = "http.resp.status"

    def counts(rows):
        return Counter((r["http.req.path"], r["http.req.method"], r[status]) for r in rows)

    changed = 0
    for key, prior in old.items():
        current = new[key]
        assert counts(prior["poll"]) == counts(current["poll"])
        replaced = {}
        for a, b in zip(prior["poll"], current["poll"], strict=True):
            assert {**a, status: b[status]} == b
            if a != b:
                replaced[a[_ID]] = b[status]
        assert len(replaced) in (0, 2)
        changed += bool(replaced)
        for (t, a), (s, b) in zip(prior["stream"], current["stream"], strict=True):
            assert t == s and {**a, status: replaced.get(a[_ID], a[status])} == b
    assert changed == 2 * affected
