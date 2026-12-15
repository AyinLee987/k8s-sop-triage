"""Offline recovery decisions from synthetic frontend completions and errors."""

import json
from types import SimpleNamespace

import pytest

from triage import remediate
from triage.kube import KubeResult


def complete(key, status=200, ms=15, *, path="/cart/checkout"):
    return {
        "message": "request complete",
        "timestamp": "2026-01-01T00:00:01.012Z",
        "session": "shopper",
        "http.req.id": key,
        "http.req.method": "POST" if path == "/cart/checkout" else "GET",
        "http.req.path": path,
        "http.resp.status": status,
        "http.resp.took_ms": ms,
    }


def pages(count, *, slow=0, failed=0):
    # The slow subset consists exclusively of successful page requests.
    assert slow + failed <= count
    return [
        complete(f"page-{n}", 503 if n < failed else 200, 300 if failed <= n < failed + slow else 15, path="/")
        for n in range(count)
    ]


def observe(*windows):
    polls = iter(KubeResult(True, "\n".join(map(json.dumps, rows))) for rows in windows)
    delay = 15 * (len(windows) - 1)
    return remediate.observe(
        SimpleNamespace(_run=lambda *_: next(polls)),
        "2026-01-01T00:00:00Z",
        min_seconds=delay,
        max_seconds=delay,
        sleep=lambda _: None,
    )


@pytest.mark.parametrize("sequence", ["error_first", "completion_first", "earlier_poll"])
def test_checkout_200_conflicts_with_an_explicit_failure_for_the_same_request(sequence):
    before = observe([*pages(28), complete("ok"), complete("failed", 500)])
    error = {
        **complete("same", 500),
        "timestamp": "2026-01-01T00:00:01.011Z",
        "message": "request error",
        "level": "error",
        "error": "failed to complete the order: rpc error: code = Unavailable desc = connection refused",
    }
    del error["http.resp.took_ms"]
    clean = [*pages(28), complete("ok"), complete("same")]
    if sequence == "earlier_poll":
        after = observe([error], clean)
    elif sequence == "error_first":
        after = observe([error, *clean])
    else:
        after = observe([*clean, error])
    assert not after["resolved"]
    assert not remediate.improved(before, after)


@pytest.mark.parametrize("status", [500, 422])
def test_only_the_failures_got_faster(status):
    successes = [*pages(27), complete("ok")]
    before = observe([*successes, complete("a", 500, 1100), complete("b", 500, 1500)])
    after = observe([*successes, complete("a", status), complete("b", status)])
    assert (before["slow_180ms"], after["slow_180ms"]) == (2, 0)
    assert before["checkout_failed"] == after["checkout_failed"] == 2
    assert not after["resolved"]
    assert not remediate.improved(before, after)


def test_moving_the_only_500_from_checkout_to_cart_does_not_clear_the_outage():
    shared = [*pages(27), complete("ok")]
    before = observe([*shared, complete("order", 500), complete("cart", path="/cart")])
    after = observe([*shared, complete("order"), complete("cart", 500, path="/cart")])
    assert before["http_500"] == after["http_500"] == 1
    assert (before["checkout_failed"], after["checkout_failed"]) == (1, 0)
    assert not after["resolved"]
    assert not remediate.improved(before, after)


def test_same_503_count_on_a_tenth_of_the_traffic_is_a_regression():
    orders = [complete("one"), complete("two")]
    before = observe([*pages(298, slow=279, failed=19), *orders])
    after = observe([*pages(28, failed=19), *orders])
    assert (before["requests"], after["requests"]) == (300, 30)
    assert before["http_500"] == after["http_500"] == 19
    assert not after["resolved"]
    assert not remediate.improved(before, after)


def test_same_checkout_failure_count_can_hide_a_fivefold_rise_in_failure_rate():
    orders = [complete("ok"), complete("failed", 500)]
    before = observe([*pages(100, slow=60), *orders, *(complete(f"order-{i}") for i in range(8))])
    after = observe([*pages(108), *orders])
    assert before["requests"] == after["requests"] == 110
    assert before["checkout_failed"] == after["checkout_failed"] == 1
    assert (before["checkout_attempts"], after["checkout_attempts"]) == (10, 2)
    assert not after["resolved"]
    assert not remediate.improved(before, after)


def test_successful_pages_really_speed_up_with_stable_failure_rates():
    orders = [complete("ok"), complete("failed", 500)]
    before = observe([*pages(98, slow=16), *orders])
    after = observe([*pages(98, slow=4), *orders])
    assert not after["resolved"]
    assert remediate.improved(before, after)


@pytest.mark.parametrize("slow", [0, 8])
def test_checkout_errors_really_clear_without_a_new_page_failure(slow):
    shared = [*pages(28, slow=slow), complete("ok")]
    before = observe([*shared, complete("failed", 500)])
    after = observe([*shared, complete("recovered")])
    assert after["http_500"] == after["checkout_failed"] == 0
    assert after["resolved"] is (slow == 0)
    assert remediate.improved(before, after)


@pytest.mark.parametrize("prior_attempts, allowed", [(3, True), (4, True), (5, False)])
def test_checkout_failure_rate_guard_compares_exact_fractions(prior_attempts, allowed):
    orders = [complete("ok"), complete("bad", 500)]
    before = observe(
        [
            *pages(100 - prior_attempts, slow=24),
            *orders,
            *(complete(f"old-{i}") for i in range(prior_attempts - 2)),
        ]
    )
    after = observe([*pages(98, slow=3), *orders])
    assert remediate.improved(before, after) is allowed


@pytest.mark.parametrize("n, allowed", [(59, True), (60, True), (61, False)])
def test_server_failure_rate_guard_compares_exact_fractions(n, allowed):
    orders = [complete("ok"), complete("another")]
    before = observe([*pages(n - 2, slow=18, failed=1), *orders])
    after = observe([*pages(28, slow=1, failed=1), *orders])
    assert remediate.improved(before, after) is allowed


def test_normal_cart_redirects_can_speed_up_but_checkout_redirects_are_failures():
    before = observe(
        [
            *pages(20),
            *(complete(f"c{i}", 302, 200, path="/cart") for i in range(8)),
            complete("ok"),
            complete("failure", 302, 300),
        ]
    )
    after = observe(
        [
            *pages(20),
            *(complete(f"c{i}", 302, 20, path="/cart") for i in range(8)),
            complete("ok"),
            complete("failure", 302, 300),
        ]
    )
    assert (before["slow_non_error"], after["slow_non_error"]) == (8, 0)
    assert before["checkout_failed"] == after["checkout_failed"] == 1
    assert not after["resolved"] and remediate.improved(before, after)


def test_a_frontend_error_and_success_are_contradictory_without_an_explicit_error_status():
    error = {**complete("order"), "message": "request error", "error": "payment unavailable"}
    del error["http.resp.status"]
    result = observe([*pages(28), complete("ok"), error, complete("order")])
    assert not remediate.reliable_observation(result)
    assert result.get("observation_error") and not result["resolved"]
