"""Exact improvement boundaries and ambiguous frontend records. Synthetic single-poll windows only."""

import json
from types import SimpleNamespace

import pytest

from triage import remediate
from triage.kube import KubeResult


def complete(rid, status=200, path="/cart/checkout", ms=12):
    return {
        "message": "request complete",
        "http.req.id": rid,
        "session": "shopper",
        "http.req.path": path,
        "http.resp.status": status,
        "http.resp.took_ms": ms,
    }


def decline():
    return {
        "message": "request error",
        "http.req.id": "declined",
        "session": "shopper",
        "http.req.path": "/cart/checkout",
        "error": "cannot process visa_electron credit cards",
    }


def observe(*extra, total=30, slow=0):
    rows = [complete("ok")]
    rows.extend(complete(f"home-{i}", path="/", ms=180 if i < slow else 12) for i in range(total - 1))
    lines = "\n".join(row if isinstance(row, str) else json.dumps(row) for row in [*rows, *extra])
    backend = SimpleNamespace(_run=lambda args, timeout: KubeResult(True, lines))
    return remediate.observe(backend, "synthetic", min_seconds=0, max_seconds=0)


def partial(slow, total):
    # The same outstanding server error precludes full recovery, even at <= 2% slow.
    obs = observe(complete("error", 503, "/"), total=total - 1, slow=slow)
    assert not obs["resolved"] and obs["http_500"] == 1
    assert (obs["slow_180ms"], obs["requests"]) == (slow, total)
    return obs


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ((4, 30), (2, 30), True),  # Exactly half, despite 0.133 -> 0.067.
        ((15, 31), (8, 33), False),  # Slightly over half, displayed as 0.484 -> 0.242.
        ((4, 101), (1, 49), False),
        ((4, 101), (1, 51), False),  # Better than half but initially below 4%.
        ((4, 100), (1, 50), True),  # Both inclusive thresholds bind.
    ],
)
def test_partial_improvement_uses_exact_counts(before, after, expected):
    assert remediate.improved(partial(*before), partial(*after)) is expected


def test_legacy_summaries_with_only_shares_keep_the_old_decision():
    old = {"http_500": 1, "checkout_failed": 0, "share_slow": 0.24, "resolved": False}
    assert remediate.improved(old, {**old, "share_slow": 0.12})
    assert not remediate.improved(old, {**old, "share_slow": 0.121})


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("missing", ["requests", "slow_180ms"])
def test_user_v2_cannot_fall_back_to_display_share(side, missing):
    pair = [partial(9, 30), partial(3, 30)]
    assert pair[side]["traffic_scope"] == "user-v2" and remediate.improved(*pair)
    del pair[side][missing]
    assert not remediate.improved(*pair)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("bad", [None, True, 1.0, "1", -1, 31])
def test_invalid_raw_slow_count_is_not_a_legacy_summary(side, bad):
    pair = [partial(9, 30), partial(3, 30)]
    pair[side]["slow_180ms"] = bad
    assert not remediate.improved(*pair)
    for obs in pair:
        del obs["traffic_scope"]
    assert not remediate.improved(*pair)


def duplicate(row, key, last):
    """Append the same field again, preserving its first value on the wire."""
    return json.dumps(row)[:-1] + ", " + json.dumps({key: last})[1:]


@pytest.mark.parametrize(
    ("key", "last"),
    [
        ("http.resp.status", 200),
        ("session", "x-readiness-probe"),
        ("http.req.path", "/_healthz"),
        ("http.req.id", "declined"),
        ("message", "debug"),
    ],
)
def test_duplicate_completion_key_cannot_hide_a_failed_order(key, last):
    failed = complete("failed", 500)
    wire = duplicate(failed, key, last)
    # A last-value-wins decoder would incorrectly conclude recovery in each case.
    assert observe(json.loads(wire), decline())["resolved"]
    obs = observe(wire, decline())
    assert obs["invalid_requests"] == 1 and obs["observation_error"]
    assert not obs["resolved"] and not remediate.improved(observe(failed), obs)


def test_json_escapes_do_not_hide_a_duplicate_completion_marker():
    wire = duplicate(complete("failed", 500), "message", "debug").replace(
        '"message": "request complete"', r'"mess\u0061ge": "request\u0020complete"'
    )
    assert "request complete" not in wire and json.loads(wire)["message"] == "debug"
    obs = observe(wire)
    assert obs["invalid_requests"] == 1 and not obs["resolved"]


@pytest.mark.parametrize(
    ("key", "first"),
    [
        ("error", "payment timeout"),
        ("session", "x-liveness-probe"),
        ("http.req.id", "different"),
        ("http.req.path", "/"),
        ("message", "debug"),
    ],
)
def test_ambiguous_decline_cannot_credit_an_actual_500(key, first):
    failed = complete("declined", 500)
    valid = decline()
    assert observe(failed, valid)["resolved"]
    obs = observe(failed, duplicate({**valid, key: first}, key, valid[key]))
    assert obs["checkout_failed"] == obs["http_500"] == 1
    assert obs["card_rejected"] == 0 and not obs["resolved"]


def test_unrelated_json_escapes_do_not_invalidate_the_observation():
    noise = r'{"message":"debug","name":"ignored","name":"\u4f60"}'
    assert observe(noise)["resolved"]


@pytest.mark.parametrize("scope", [None, "future"])
def test_mixed_observation_scopes_do_not_show_improvement(scope):
    before, after = partial(9, 30), partial(3, 30)
    if scope:
        before["traffic_scope"] = scope
    else:
        del before["traffic_scope"]
    assert not remediate.improved(before, after)


def test_all_small_equal_and_unequal_sample_sizes_at_the_half_boundary():
    # Keep one unresolved non-order error on both sides to isolate the latency criterion.
    def obs(n, slow):
        return {
            "traffic_scope": "user-v2",
            "requests": n,
            "slow_180ms": slow,
            "share_slow": round(slow / n, 3),
            "checkout_attempts": 2,
            "http_500": 1,
            "checkout_failed": 0,
            "resolved": False,
        }

    for n in range(30, 43):
        for m in range(30, 43):
            for b in range(n + 1):
                expected_max = b * m // (2 * n)
                for a in (expected_max, expected_max + 1):
                    expected = 25 * b >= n and a <= expected_max
                    assert remediate.improved(obs(n, b), obs(m, a)) is expected, (b, n, a, m)
