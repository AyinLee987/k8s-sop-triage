"""Replay the real loop's decisions with synthetic frontend windows, without calling any service."""

from types import SimpleNamespace

import pytest
from test_reflect_trials import record, window

from triage import remediate
from triage import repair_evidence as evidence


def unavailable(ok=False):
    frontend = SimpleNamespace(_run=lambda *_: SimpleNamespace(ok=ok, stdout=""))
    return remediate.observe(frontend, "start", min_seconds=0, max_seconds=0)


def batch(monkeypatch, *readings):
    result = record(
        monkeypatch,
        window(80),
        *readings,
        targets=("frontend",),
        outcome="rounds_exhausted",
    )
    return result["rounds"][0]


def replay(rnd):
    return evidence.verified_round(rnd, rnd["before"], "batch")


def replace(rnd, field, value):
    # Change both copies. Mirror equality alone must not validate a wrong decision.
    rnd[field] = rnd["trials"][0][field] = value


@pytest.mark.parametrize("empty", [False, True])
def test_real_failed_read_or_empty_first_poll_is_valid_retry_evidence(monkeypatch, empty):
    initial = unavailable(ok=empty)
    assert remediate.consistent_observation(initial) and not remediate.reliable_observation(initial)
    lines, current = replay(batch(monkeypatch, initial, window(30)))
    assert current == window(30)
    assert "首测　本次观察无法核验" in "\n".join(lines)
    lines, current = replay(batch(monkeypatch, initial, unavailable(), window(65)))
    assert current == window(65) and "改动已撤销" in "\n".join(lines)


@pytest.mark.parametrize("field", ["observation_first", "observation", "after_rollback"])
@pytest.mark.parametrize("marker", ["observation_revision", "traffic_scope", "summary_revision"])
def test_even_discarded_windows_need_the_same_version(monkeypatch, field, marker):
    rnd = batch(monkeypatch, window(75), window(70), window(80))
    changed = dict(rnd[field])
    del changed[marker]
    replace(rnd, field, changed)
    if field == "after_rollback":
        replace(rnd, "effective_observation", changed)
    with pytest.raises(ValueError):
        replay(rnd)


def test_rolled_back_windows_must_be_consistent_not_merely_unreliable(monkeypatch):
    rnd = batch(monkeypatch, window(75), window(70), window(80))
    replace(rnd, "observation_first", {**unavailable(), "resolved": True})
    with pytest.raises(ValueError):
        replay(rnd)
    replace(rnd, "observation_first", window(75))
    replace(rnd, "observation", {**window(70), "checkout_failed": 20})
    with pytest.raises(ValueError):
        replay(rnd)


def test_round_cannot_add_a_first_poll_or_use_a_number_as_the_kept_decision(monkeypatch):
    rnd = batch(monkeypatch, window(30))
    rnd["kept"] = 1
    with pytest.raises(ValueError):
        replay(rnd)
    rnd.update(kept=True, observation_first=window(75))
    with pytest.raises(ValueError):
        replay(rnd)


def test_kept_and_retry_must_agree_with_the_actual_loop(monkeypatch):
    kept = batch(monkeypatch, window(75), window(30))
    replace(kept, "observation", window(60))
    replace(kept, "effective_observation", window(60))
    with pytest.raises(ValueError):
        replay(kept)
    rolled_back = batch(monkeypatch, window(75), window(70), window(80))
    for field in ("observation_first", "observation"):
        previous = rolled_back[field]
        replace(rolled_back, field, window(20))
        with pytest.raises(ValueError):
            replay(rolled_back)
        replace(rolled_back, field, previous)
    del rolled_back["observation_first"], rolled_back["trials"][0]["observation_first"]
    with pytest.raises(ValueError):
        replay(rolled_back)


def engineer(*steps):
    return {
        "scenario": "demo",
        "before": window(80),
        "resolved": False,
        "outcome": "not_resolved",
        "steps": [{"n": i, "operation": "synthetic", **step} for i, step in enumerate(steps, 1)],
    }


def test_engineer_uses_previous_step_not_initial_or_failed_first_measurement():
    # 20 is below half of 80 or 60, but not of the actual pre-step baseline 30.
    fix = engineer(
        {"observation": window(30), "improved": True},
        {"observation_first": window(60), "observation": window(20), "improved": False},
    )
    assert evidence.complete_fix(fix, "demo")
    step = fix["steps"][1]
    step["improved"] = True
    assert not evidence.complete_fix(fix, "demo")
    step["improved"] = False
    step.pop("observation_first")
    assert not evidence.complete_fix(fix, "demo")
    for first in (None, window(10), {**unavailable(), "observation_revision": "unknown"}):
        step["observation_first"] = first
        assert not evidence.complete_fix(fix, "demo")


def test_engineer_continues_after_recovery_and_retries_only_unreliable_first_sample():
    fix = engineer(
        {"observation": window(0), "improved": True},
        {"observation": window(20), "improved": False},
    )
    assert evidence.complete_fix(fix, "demo")
    fix["steps"][1]["observation_first"] = unavailable()
    assert evidence.complete_fix(fix, "demo")
    fix["steps"][1]["observation_first"] = window(20)
    assert not evidence.complete_fix(fix, "demo")


def test_no_regrading_unversioned_decisions_but_no_mixing_with_new_attempts(monkeypatch):
    rnd = batch(monkeypatch, window(30))
    replace(rnd, "observation", window(60))
    replace(rnd, "effective_observation", window(60))
    for field in ("before", "observation", "effective_observation"):
        for marker in ("observation_revision", "summary_revision", "seconds_basis"):
            rnd[field].pop(marker)
    assert replay(rnd)[1]["slow_180ms"] == 60
    replace(rnd, "observation_first", unavailable())
    with pytest.raises(ValueError):
        replay(rnd)

    fix = engineer({"observation": window(30), "improved": False})
    for obs in (fix["before"], fix["steps"][0]["observation"]):
        for marker in ("observation_revision", "summary_revision", "seconds_basis"):
            obs.pop(marker)
    assert evidence.complete_fix(fix, "demo")
    fix["steps"][0]["observation_first"] = unavailable()
    assert not evidence.complete_fix(fix, "demo")
