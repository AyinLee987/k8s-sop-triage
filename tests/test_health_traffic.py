"""Synthetic frontend polls only. Health traffic must not change user recovery or delay."""

import json
from types import SimpleNamespace

import pytest

from triage import remediate
from triage.kube import KubeResult


def complete(rid, path="/", *, ms=12, status=200, **fields):
    return {
        "message": "request complete",
        "http.req.id": rid,
        "http.req.path": path,
        "http.resp.status": status,
        "http.resp.took_ms": ms,
        **fields,
    }


def users(n, slow=0):
    return [complete("a", "/cart/checkout"), complete("b", "/cart/checkout")] + [
        complete(f"page-{i}", ms=180 if i < slow else 12) for i in range(n - 2)
    ]


def body(rows):
    return "\n".join(map(json.dumps, rows))


def observe(*polls, on_sample=None):
    responses = iter(polls)
    lc = SimpleNamespace(_run=lambda *_: KubeResult(True, body(next(responses))))
    waits = []
    stats = remediate.observe(
        lc, "start", min_seconds=0, max_seconds=15 * (len(polls) - 1), sleep=waits.append, on_sample=on_sample
    )
    assert waits == [15] * (len(polls) - 1)
    return stats


@pytest.mark.parametrize("n,slow", [(49, 1), (29, 0), (19, 1)])
def test_one_health_completion_cannot_cross_recovery_or_slow_share_thresholds(n, slow):
    rows = users(n, slow)
    before = observe(rows)
    after = observe(rows + [complete("probe", "/_healthz", ms=0)])  # No cookie.
    control = observe(rows + [complete("customer")])
    assert before["traffic_scope"] == "user-v2" and before["excluded_health_lines"] == 0
    assert after == {**before, "excluded_health_lines": 1}
    assert not after["resolved"] and not remediate.improved(before, after)
    assert after["requests"] == n and after["slow_180ms"] == slow
    if n == 19:
        # The 5% boundary is strict, independent of the recovery gate.
        assert after["share_slow"] > 0.05 == control["share_slow"]
    else:
        assert control["resolved"] and remediate.improved(before, control)


def test_probe_volume_cannot_halve_slow_share_even_with_recovery_out_of_reach():
    rows = users(40, slow=4)
    before = observe(rows)
    after = observe(rows + [complete(f"probe-{i}", "/_healthz") for i in range(40)])
    control = observe(users(80, slow=4))
    assert after["excluded_health_lines"] == 40 and not remediate.improved(before, after)
    assert not control["resolved"] and remediate.improved(before, control)


def test_exact_paths_or_sessions_only_and_existing_synthetic_exclusions_take_precedence():
    probes = [
        complete("ready", session="x-readiness-probe", status=500),
        complete("live", "/cart/checkout", session="x-liveness-probe", ms=900),
        complete("both", "/_healthz", session="x-readiness-probe"),
    ]
    synthetic = [
        complete(s, "/_healthz", session=s)
        for s in (
            "00000000-0000-4000-8000-00000000a001",
            "00000000-0000-4000-8000-00000000a002",
            "b05e0001-test",
        )
    ]
    real = [
        complete("1", "/_healthz/", session="x-liveness-probe-extra"),
        complete("2", "/_healthzone", session="prefix-x-readiness-probe", ms=180),
        complete("3", "/static/item", status=503),
    ]
    stats = observe(probes + synthetic + real)
    assert stats["excluded_health_lines"] == 3
    assert stats["requests"] == 3 and stats["slow_180ms"] == stats["http_500"] == 1
    assert stats["checkout_attempts"] == 0


def test_exclusion_precedes_id_validation_deduplication_and_status_checks():
    probes = [
        complete([], "/_healthz"),
        complete("bad", None, status=None, ms=None, session="x-liveness-probe"),
        complete("a", "/_healthz", status=500),  # Same ID as the first successful order.
    ]
    stats = observe(probes + users(30))
    assert stats["excluded_health_lines"] == 3 and stats["resolved"]
    assert stats["duplicate_requests"] == stats["invalid_requests"] == stats["http_500"] == 0
    invalid = observe(probes + users(30) + [complete("bad", "/_healthz/", status=None)])
    assert invalid["observation_error"] == "invalid_request_complete"
    assert invalid["invalid_requests"] == 1 and not invalid["resolved"]


@pytest.mark.parametrize("session", ["x-readiness-probe", "x-liveness-probe"])
def test_health_error_cannot_excuse_customer_checkout_failure(session):
    rows = users(30) + [complete("failed", "/cart/checkout", status=500)]
    error = {
        "message": "request error",
        "http.req.id": "failed",
        "http.req.path": "/cart/checkout",
        "error": "cannot process visa_electron credit cards",
    }
    stats = observe(rows + [{**error, "session": session}])
    assert stats["card_rejected"] == stats["excluded_health_lines"] == 0 and not stats["resolved"]
    control = observe(rows + [error])
    assert control["card_rejected"] == 1 and control["resolved"]


def test_final_poll_alone_counts_lines_and_supplies_filtered_rows_with_original_body():
    first = [complete("old", "/cart/checkout"), complete("fake", "/cart/checkout", session="x-readiness-probe")]
    last = users(30) + [complete("same", "/_healthz")] * 2
    captured = []
    stats = observe(first, last, on_sample=lambda *args: captured.append(args))
    assert stats["excluded_health_lines"] == 2 and stats["duplicate_requests"] == 0
    assert stats["seconds"] == 15 and stats["requests"] == 30
    [(snapshot, rows, raw)] = captured
    assert snapshot == stats and raw == body(last)
    assert [row.request_id for row in rows] == [event["http.req.id"] for event in users(30)]


def test_health_only_is_not_a_sample_or_recovery():
    stats = observe(
        [complete(str(i), "/_healthz") for i in range(50)],
        on_sample=lambda *_: pytest.fail("unexpected sample"),
    )
    assert stats["excluded_health_lines"] == 50 and stats["requests"] == 0
    assert stats["share_slow"] is None and not stats["resolved"]
