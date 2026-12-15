"""Verify generated events against both collectors, using synthetic ranks only."""

import json
from copy import deepcopy

import pytest

from experiments.log_sample import rank_replay as replay

RANKS = {
    "legacy_possible": True,
    "requests": 11,
    "orders": 5,
    "slow": 7,
    "p50_ms": 220,
    "p90_ms": 430,
    "p99_ms": 460,
    "checkout_p50_ms": 300.0,
}


@pytest.mark.parametrize(("extra", "upper"), [((), 430), ((351,), 351)])
def test_independent_population_per_endpoint(extra, upper, monkeypatch):
    stats = deepcopy(RANKS)
    calls = []
    observe = replay.remediate.observe

    def check(lc, since, **kwargs):
        def run(*args):
            response = lc._run(*args)
            rows = list(map(json.loads, response.stdout.splitlines()))
            ids = [r["http.req.id"] for r in rows if r["message"] == "request complete"]
            assert len(ids) == len(set(ids))
            assert all(r.get("timestamp") and r.get("http.req.method") and r.get("session") for r in rows)
            calls.append(rows)
            return response

        return observe(replay.SimpleNamespace(_run=run), since, **kwargs)

    monkeypatch.setattr(replay.remediate, "observe", check)
    full = replay.endpoints(stats, 190, extra_orders=extra)
    assert stats == RANKS
    assert full["bounds"] == {
        "p50_ms": [220, 300],
        "p90_ms": [460, 460],
        "p99_ms": [460, 460],
        "checkout_p50_ms": [300, upper],
    }
    assert full["cap_ms"] == 460 and full["extra_orders"] == list(extra)
    assert len(calls) == 16
    for original, reduced in zip(calls[::2], calls[1::2], strict=True):
        (rejection,) = [r for r in original if r["message"] == "request error"]
        assert reduced == [r for r in original if r["http.req.id"] != rejection["http.req.id"]]
        assert all(r["http.resp.status"] == 200 for r in reduced)

    assert full["cases"]["checkout_p50_ms"]["maximum"]["after"]["current_checkout_p50_ms"] == (300 + upper) / 2
    for metric, targets in full["bounds"].items():
        for side, target in zip(("minimum", "maximum"), targets, strict=True):
            case = full["cases"][metric][side]
            assert case["value"] == target == case["after"][metric]
            assert case["before"]["checkout_p50_ms"] == case["before"]["current_checkout_p50_ms"] == 300
            assert case["before"]["card_rejected"] == 1 and case["after"]["card_rejected"] == 0
            assert case["before"]["requests"] == 11 and case["after"]["requests"] == 10
            assert case["before"]["slow_180ms"] == 7 and case["after"]["slow_180ms"] == 6
            groups = case["buckets"]
            assert sum(b["count"] for b in groups) == 11
            assert sum(b["count"] for b in groups if b["checkout"]) == 5
            (bad,) = [b for b in groups if b["card_refusals"]]
            assert bad["checkout"] and bad["ms"] == 190 and bad["http_500"] == bad["card_refusals"] == 1
    payload = json.dumps(full, allow_nan=False)
    assert json.loads(payload) == full
    for term in (
        "http.req",
        "request complete",
        "session",
        "timestamp",
        "2000-01",
        "visa_electron",
        "synthetic-",
    ):
        assert term not in payload


@pytest.mark.parametrize("duration", [0, 179, 180, 181])
def test_refusal_and_success_at_identical_durations(duration):
    stats = {
        "requests": 2,
        "orders": 2,
        "slow": 2 if duration >= 180 else 0,
        "legacy_possible": True,
        **dict.fromkeys(replay.rank_removal.METRICS, duration),
    }
    full = replay.endpoints(stats, duration, extra_orders=[duration])
    assert full["cap_ms"] == max(180, duration)
    for metric, sides in full["cases"].items():
        for case in sides.values():
            after = case["after"]
            assert case["before"][metric] == after[metric] == duration
            assert after["slow_180ms"] == int(duration >= 180)
            assert after["checkout_attempts"] == 1 and after["checkout_failed"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"orders": 1},
        {"orders": False},
        {"requests": 10001},
        {"legacy_possible": False},
        {"current_template": True},
        {"checkout_p50_ms": 220.5},
        {"slow": 12},
        {"slow": False},
        {"p50_ms": None},
        {"p99_ms": 0},
        {"checkout_p50_ms": float("nan")},
    ],
)
def test_invalid_or_infeasible_rank_selection_never_observed(change, monkeypatch):
    monkeypatch.setattr(replay.remediate, "observe", lambda *_a, **_k: pytest.fail("unexpected observation"))
    with pytest.raises(ValueError):
        replay.endpoints(RANKS | change, 190)


def test_matching_duration_cannot_substitute_for_a_missing_pinned_success(monkeypatch):
    original = replay.rank_removal.witness

    def missing(*args, **kwargs):
        return original(*args, **(kwargs | {"extra_orders": ()}))

    monkeypatch.setattr(replay.rank_removal, "witness", missing)
    with pytest.raises(ValueError, match="required checkout"):
        replay.endpoints(RANKS | {"slow": 8}, 190, extra_orders=(190,))


@pytest.mark.parametrize("key", ["card_rejected", "slow_180ms", "checkout_p50_ms"])
def test_collector_disagreement_stops_the_replay(monkeypatch, key):
    observe = replay.remediate.observe

    def corrupt(*args, **kwargs):
        measurement = observe(*args, **kwargs)
        measurement[key] += 1
        return measurement

    monkeypatch.setattr(replay.remediate, "observe", corrupt)
    with pytest.raises(ValueError, match="collector difference|arithmetic median"):
        replay.endpoints(RANKS, 190)


def test_wrong_endpoint_fails_even_if_original_summary_is_preserved(monkeypatch):
    original = replay.rank_removal.witness

    def swap(stats, removed, key, value, **kwargs):
        return original(stats, removed, key, 430 if key == "checkout_p50_ms" else value, **kwargs)

    monkeypatch.setattr(replay.rank_removal, "witness", swap)
    with pytest.raises(ValueError, match="rank mismatch"):
        replay.endpoints(RANKS, 190)
