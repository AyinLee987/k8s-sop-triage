"""Mutations of actual collector summaries. No live requests or recorded traces."""

from types import SimpleNamespace

import pytest
from test_observation_integrity import completed, logs, observe, refused
from test_reflect_trials import pair

from boutique import reflect
from triage import remediate as rem
from triage.kube import KubeResult


@pytest.mark.parametrize(
    "change",
    [
        {"observation_revision": "unknown"},
        {"observation_revision": "frontend-v3"},
        {"summary_revision": None},
        {"traffic_scope": None},
        {"resolved": True},
        {"resolved": 0},
        {"resolved": None},
        {"checkout_failed": False},
        {"checkout_attempts": 3},
        {"checkout_5xx": 2},
        {"other_4xx": 42},
        {"slow_non_error": 1},
        {"checkout_succeeded": -1},
        {"checkout_p50_ms": None},
        {"checkout_p50_ms": float("nan")},
        {"slow_180ms": 2},
        {"http_500": 42},
        {"share_slow": False},
        {"share_slow": 1},
        {"invalid_requests": 1},
        {"duplicate_requests": -1},
        {"excluded_health_lines": None},
        {"p50_ms": 3000},
        {"card_rejected": 2},
        {"legacy_card_rejected": 1},
        {"observation_error": "frontend_logs_unavailable"},
        {"observation_error": ""},
    ],
)
def test_one_failed_order_cannot_be_replayed_with_an_inconsistent_verdict_or_counters(change):
    before = observe(completed("success"), completed("broken", 500))
    after = observe(completed("success"), completed("broken", 500), refused("broken"))
    assert rem.reliable_observation(before) and not before["resolved"]
    assert rem.reliable_observation(after) and after["resolved"] and rem.improved(before, after)
    bad = {**before, **change}
    assert not rem.consistent_observation(bad) and not rem.reliable_observation(bad)
    assert not rem.improved(bad, after) and not rem.improved(before, bad)


def test_complete_and_failed_samples_are_distinct_from_internally_inconsistent_records():
    ok = observe(completed("ok"))
    for field in ok.keys() - {"observation_revision", "since"}:
        assert not rem.consistent_observation({k: v for k, v in ok.items() if k != field}), field
    for reply in (
        KubeResult(False, logs([completed("ok")])),
        KubeResult(True, ""),
        KubeResult(True, logs([completed("ok"), completed("ok", 500)])),
    ):
        client = SimpleNamespace(_run=lambda *_, value=reply: value)
        result = rem.observe(client, "x", min_seconds=0, max_seconds=0)
        assert rem.consistent_observation(result) and not rem.reliable_observation(result)
    archive = {k: v for k, v in ok.items() if k != "observation_revision"}
    assert not rem.reliable_observation(archive)
    archive.pop("seconds_basis")
    archive.pop("summary_revision")
    assert rem.reliable_observation(archive)
    assert not rem.improved(archive, ok) and not rem.improved(ok, archive)


def test_new_repair_run_cannot_fall_back_to_legacy_when_all_trial_metadata_is_missing(monkeypatch):
    run = pair(monkeypatch)
    run.pop("verification")
    for rnd in run["rounds"]:
        rnd.pop("trials")
    with pytest.raises(ValueError):
        reflect.material(run, "slow", "C")
    # Only the initial observation and read-only diagnosis are shown in B.
    assert reflect.material(run, "slow", "B")


def checkout(failures, median_jump=False, slow_pages=0):
    pages = [completed(f"p-{i}", path="/", ms=220 if i < slow_pages else 12) for i in range(28)]
    orders = [completed("success", ms=450 if median_jump else 12)]
    orders.extend(completed(f"failed-{i}", 500) for i in range(failures))
    return observe(*pages, *orders, home=0)


@pytest.mark.parametrize("earlier", [1, 2])
def test_checkout_crossing_200ms_with_outstanding_failures_is_not_an_improvement(earlier):
    before = checkout(earlier, slow_pages=10)
    after = checkout(1, median_jump=True)
    assert (before["checkout_p50_ms"], after["checkout_p50_ms"]) == (12, 231)
    assert (before["slow_180ms"], after["slow_180ms"]) == (10, 1)
    assert not rem.improved(before, after)
    # If the failures disappear, retaining the action as a partial fix is still possible.
    recovered = observe(completed("success", ms=231), completed("other", ms=231), home=28)
    assert not recovered["resolved"] and rem.improved(before, recovered)
    assert rem.improved(before, checkout(1))
