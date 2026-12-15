"""One fixed since-time, several successful polls. No cluster or wall-clock sleeps."""

import json
from types import SimpleNamespace

import pytest

from triage import remediate
from triage.kube import KubeResult


def done(key, status=200, path="/cart/checkout"):
    return {
        "message": "request complete",
        "session": "buyer",
        "http.req.id": key,
        "http.req.path": path,
        "http.resp.status": status,
        "http.resp.took_ms": 12,
    }


def healthy():
    return [done(f"home-{i}", path="/") for i in range(28)] + [done("a"), done("b")]


def observe(*polls):
    since = "2026-01-01T00:00:00Z"
    outputs = ["\n".join(map(json.dumps, poll)) for poll in polls]
    sequence, samples = iter(outputs), []

    def read(args, timeout):
        assert f"--since-time={since}" in args
        return KubeResult(True, next(sequence))

    wait = 15 * (len(polls) - 1)
    obs = remediate.observe(
        SimpleNamespace(_run=read),
        since,
        min_seconds=wait,
        max_seconds=wait,
        sleep=lambda _: None,
        on_sample=lambda *args: samples.append(args),
    )
    assert next(sequence, None) is None
    if samples:
        [(summary, rows, text)] = samples
        assert summary == obs and len(rows) == obs["requests"] and text == outputs[-1]
    return obs, samples


@pytest.mark.parametrize("last", [[], [done("lost")]], ids=["missing", "rewritten-as-200"])
def test_failed_order_must_not_vanish_or_change_in_the_final_poll(last):
    obs, samples = observe([done("lost", 500)], healthy() + last)
    assert obs.get("observation_error") and not obs["resolved"] and not samples


def test_only_the_middle_poll_saw_the_missing_request():
    rows = healthy()
    obs, samples = observe(rows[:1], rows[:2] + [done("middle", 500)], rows)
    assert obs.get("observation_error") and not obs["resolved"] and not samples


def test_final_poll_may_restore_missing_rows_reorder_and_change_duplicate_counts():
    rows = healthy()
    obs, samples = observe(rows[:2] + [rows[0]] * 2, rows[1:3], [*reversed(rows), rows[-1]])
    assert obs["resolved"] and obs["requests"] == 30 and obs["duplicate_requests"] == 1
    assert len(samples) == 1


def test_orphan_refusal_in_an_earlier_poll_cannot_credit_a_later_500():
    error = {
        "message": "request error",
        "session": "buyer",
        "http.req.id": "failed",
        "http.req.path": "/cart/checkout",
        "error": "cannot process visa_electron credit cards",
    }
    obs, samples = observe([done("a"), error], healthy() + [done("failed", 500)])
    assert not obs.get("observation_error") and not obs["resolved"] and obs["card_rejected"] == 0
    assert len(samples) == 1


@pytest.mark.parametrize("first", [[done("shopper")], [done("a", path="/cart")]])
def test_even_a_missing_success_or_changed_path_can_skew_the_denominator(first):
    stats, samples = observe(first, healthy())
    assert stats["observation_error"] == "inconsistent_frontend_window"
    assert "无法判断" in remediate.describe(stats)
    assert not samples and not remediate.reliable_observation(stats)
    good, _ = observe(healthy())
    assert not remediate.improved(stats, good) and not remediate.improved(good, stats)


def test_unkeyed_completions_keep_multiplicity_and_failed_reads_contribute_nothing():
    page = done("", path="/")
    stats, _ = observe([page, page], [page, *healthy()])
    assert stats["observation_error"] == "inconsistent_frontend_window"
    assert observe([page, page], [page, page, *healthy()])[0]["resolved"]

    polls = iter(
        [
            KubeResult(False, json.dumps(done("lost", 500))),
            KubeResult(True, "\n".join(map(json.dumps, healthy()))),
        ]
    )
    result = remediate.observe(
        SimpleNamespace(_run=lambda *_: next(polls)),
        "start",
        min_seconds=15,
        max_seconds=15,
        sleep=lambda _: None,
    )
    assert result["resolved"] and result["requests"] == 30


@pytest.mark.parametrize(
    "earlier",
    [
        [done("a"), done("a", 500)],
        [done("a", 500), done("a")],
        [{**done("lost", 500), "http.resp.took_ms": None}],
    ],
)
def test_invalid_completion_in_successful_earlier_poll_cannot_be_silently_dropped(earlier):
    obs, samples = observe(earlier, healthy())
    assert obs.get("observation_error") == "inconsistent_frontend_window"
    assert obs["invalid_requests"] == 0  # The final poll itself is well-formed.
    assert not obs["resolved"] and not samples
