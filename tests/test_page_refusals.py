"""Recovery decisions for busy storefronts with fast, unsuccessful page views."""

import pytest
from test_observation_regression import complete, observe, pages

from triage import remediate


def shoppers(*, slow=0):
    # One more distinct request makes a full 30-request window.
    return [*pages(27, slow=slow), complete("first-order"), complete("second-order")]


@pytest.mark.parametrize("path", ["/", "/cart"])
@pytest.mark.parametrize("status", [400, 403, 404, 429, 499])
def test_one_refused_page_prevents_recovery_despite_successful_orders(path, status):
    result = observe([*shoppers(), complete("view", status, path=path)])
    assert remediate.reliable_observation(result)
    assert not result["resolved"]


@pytest.mark.parametrize("path", ["/", "/cart"])
def test_every_page_switches_from_503_to_403(path):
    def window(status):
        views = [complete(f"view-{i}", status, path=path) for i in range(28)]
        return observe([*views, complete("one"), complete("two")])

    before, after = window(503), window(403)
    assert (after["resolved"], remediate.improved(before, after)) == (False, False)


@pytest.mark.parametrize("path", ["/", "/cart"])
def test_failed_checkout_replaced_by_a_refused_page_is_no_improvement(path):
    # One slow request out of 30 keeps the partial improvement test independent
    # of the full recovery decision.
    common = [*pages(27, slow=1), complete("ok")]
    before = observe([*common, complete("order", 500), complete("view", path=path)])
    after = observe([*common, complete("order"), complete("view", 403, path=path)])
    assert not after["resolved"]
    assert not remediate.improved(before, after)


@pytest.mark.parametrize("path", ["/", "/cart"])
def test_faster_successes_cannot_hide_one_remaining_refusal(path):
    refused = complete("view", 403, path=path)
    before = observe([*shoppers(slow=8), refused])
    after = observe([*shoppers(slow=1), refused])
    assert not after["resolved"]
    assert not remediate.improved(before, after)


@pytest.mark.parametrize("path", ["/", "/cart"])
def test_a_successful_page_restores_access(path):
    before = observe([*shoppers(), complete("view", 403, path=path)])
    after = observe([*shoppers(), complete("view", 200, path=path)])
    assert after["resolved"] and remediate.improved(before, after)


@pytest.mark.parametrize(
    ("method", "path", "status", "session"),
    [
        ("GET", "/missing", 404, "shopper"),
        ("GET", "/cart/other", 403, "shopper"),
        ("POST", "/cart", 400, "shopper"),
        ("HEAD", "/", 403, "shopper"),
        ("GET", "/cart", 302, "shopper"),
        ("GET", "/", 304, "shopper"),
        ("GET", "/", 403, "x-readiness-probe"),
        ("GET", "/cart", 429, "x-liveness-probe"),
        ("GET", "/cart", 403, "b05e0001-test"),
    ],
)
def test_recovery_with_unrelated_responses_and_probes(method, path, status, session):
    extra = {
        **complete("extra", status, path=path),
        "http.req.method": method,
        "session": session,
    }
    before = observe([*shoppers(), complete("view", 503, path="/")])
    after = observe([*shoppers(), complete("view", path="/"), extra])
    assert after["resolved"] and remediate.improved(before, after)


def test_repeated_completion_does_not_fill_a_short_window_or_erase_a_refusal():
    short = [*pages(26), complete("one"), complete("two")]
    view = complete("view", path="/cart")
    assert not observe([*short, view, view])["resolved"]
    assert observe([*short, view, complete("another", path="/cart")])["resolved"]

    refused = complete("refused", 403, path="/cart")
    result = observe([*short, view, refused, refused], [*short, view, refused])
    assert remediate.reliable_observation(result)
    assert not result["resolved"]
