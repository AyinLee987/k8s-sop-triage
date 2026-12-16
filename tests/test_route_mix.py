"""Independent synthetic monitor polls for page rates and baseline-weighted latency."""

import json
from copy import deepcopy
from fractions import Fraction
from types import SimpleNamespace

import pytest
from test_observation_regression import complete, observe, pages
from test_route_snapshot import poll

from triage import remediate, route_snapshot, traffic_scope
from triage.kube import KubeResult
from triage.route_mix import compare


def _orders():
    return [complete("first-order"), complete("second-order")]


def mix(home, carts, *, other=0, slow_home=0, slow_cart=0, slow_other=0):
    """Return both projections of exactly the same final poll, including two fast orders."""
    events = _orders()
    for path, n, slow in (
        ("/", home, slow_home),
        ("/cart", carts, slow_cart),
        ("/private-path", other, slow_other),
    ):
        events.extend(complete(f"private-{path}-{i}", ms=180 if i < slow else 15, path=path) for i in range(n))
    sample = poll(*events)
    routes = route_snapshot.capture(*sample)
    assert route_snapshot.validate(sample[0], routes)
    return sample[0], routes


def _paired(before, after):
    original = deepcopy((before, after))
    answer = compare(before[0], after[0], before_routes=before[1], after_routes=after[1])
    assert (before, after) == original and answer["state"] == "checked"
    rendered = json.dumps(answer, allow_nan=False)
    for private in ("private-", "shopper", "first-order", "2026-01-01", "http.req.id"):
        assert private not in rendered
    return answer


def _bounds(report, lo, hi, missing, gate):
    routes = report["routes"]
    assert routes["state"] == "checked" and routes["uncovered"] == missing
    for key, expected in (("lower", lo), ("upper", hi)):
        terms = routes[key]
        assert isinstance(terms, list) and len(terms) == 2 and all(type(n) is int for n in terms)
        assert terms[1] > 0 and Fraction(*terms) == expected
    assert routes["slow_gate"] == gate


def test_identical_aggregate_recovery_can_hide_a_still_slow_homepage():
    before = mix(24, 74, slow_home=24)
    a, b = mix(2, 96, slow_home=2), mix(2, 96, slow_cart=2)
    assert a[0] == b[0] and a[0]["slow_180ms"] == 2
    left, right = _paired(before, a), _paired(before, b)
    assert (
        left["http"]
        == right["http"]
        == {
            "before_recovered": False,
            "after_recovered": True,
            "improved": True,
            "before_slow": [24, 100],
            "after_slow": [2, 100],
        }
    )
    assert left["pages"] == right["pages"]
    assert left["routes"]["slow"]["GET /"] == {"before": [24, 24], "after": [2, 2]}
    assert right["routes"]["slow"]["GET /"] == {"before": [24, 24], "after": [0, 2]}
    _bounds(left, Fraction(24, 100), Fraction(24, 100), 0, "fail")
    share = Fraction(74, 100) * Fraction(2, 96)
    _bounds(right, share, share, 0, "pass")


def test_a_disappearing_homepage_has_the_entire_unit_interval_for_its_post_rate():
    result = _paired(mix(24, 74, slow_home=24), mix(0, 98, slow_cart=2))
    assert result["http"]["after_recovered"]
    assert result["pages"]["GET /"]["rate"] == "no_followup"
    lower = Fraction(74, 100) * Fraction(2, 98)
    _bounds(result, lower, lower + Fraction(24, 100), 24, "unknown")


@pytest.mark.parametrize("missing,gate", [(2, "pass"), (3, "unknown")])
def test_uncovered_other_traffic_and_a_new_slow_route_at_the_inclusive_boundary(missing, gate):
    # Cart traffic is new. Only traffic from the baseline contributes to the weights.
    result = _paired(mix(98 - missing, 0, other=missing), mix(90, 8, slow_cart=8))
    _bounds(result, 0, Fraction(missing, 100), missing, gate)


def test_an_observed_other_route_uses_its_own_rate_and_an_exact_fraction():
    result = _paired(mix(94, 0, other=4), mix(96, 0, other=2, slow_other=1))
    _bounds(result, Fraction(1, 50), Fraction(1, 50), 0, "pass")


def test_missing_routes_cannot_rescue_a_lower_bound_above_the_gate():
    result = _paired(mix(50, 0, other=48), mix(48, 50, slow_home=2))
    lower = Fraction(1, 48)
    _bounds(result, lower, lower + Fraction(48, 100), 48, "fail")


def test_one_home_failure_out_of_two_after_one_out_of_twenty_eight_despite_overall_improvement():
    before = observe([*pages(28, slow=8, failed=1), *_orders()])
    after = observe(
        [*pages(2, failed=1), *(complete(f"cart-{i}", path="/cart") for i in range(26)), *_orders()]
    )
    report = compare(before, after)
    assert report["http"] == {
        "before_recovered": False,
        "after_recovered": False,
        "improved": True,
        "before_slow": [8, 30],
        "after_slow": [0, 30],
    }
    assert report["pages"]["GET /"] == {"before": [1, 28], "after": [1, 2], "rate": "more_than_double"}
    assert report["pages"]["GET /cart"]["rate"] == "no_baseline"
    assert report["routes"]["state"] == "unavailable"


def _cart(statuses):
    return observe(
        [
            *pages(30),
            *_orders(),
            *(complete(f"cart-{i}", code, path="/cart") for i, code in enumerate(statuses)),
        ]
    )


@pytest.mark.parametrize(
    "old,new,rate",
    [
        ([503, 200, 200, 200], [503, 200], "higher"),
        ([503, 200, 200, 200, 200], [503, 200], "more_than_double"),
        ([503, 200], [503, 200, 403], "lower"),
        ([503, 200], [503, 200, 302, 304], "same"),
        ([200], [503], "new_failure"),
        ([], [200], "no_baseline"),
        ([503], [302], "no_followup"),
        ([302], [], "absent"),
    ],
)
def test_page_rate_excludes_redirects_includes_refusals_and_uses_strict_doubling(old, new, rate):
    def counts(values):
        return [values.count(503), sum(code // 100 in (2, 4, 5) for code in values)]

    result = compare(_cart(old), _cart(new))
    assert result["pages"]["GET /cart"] == {"before": counts(old), "after": counts(new), "rate": rate}


@pytest.mark.parametrize("change", ["status", "slow", "other", "missing_before", "missing_after"])
def test_a_missing_or_invalid_snapshot_never_supplies_a_reweighted_verdict(change):
    before, left = mix(24, 74, slow_home=24)
    after, right = mix(2, 96, slow_cart=2)
    if change == "status":
        right["routes"]["GET /"].update(s2=1, s5=1)
    elif change == "slow":
        right["routes"]["GET /cart"]["ge180"] = 1
    elif change == "other":
        right = mix(3, 95, slow_cart=2)[1]
    elif change == "missing_before":
        left = None
    else:
        right = None
    report = _paired((before, left), (after, right))
    assert report["http"]["after_recovered"] and report["pages"] == compare(before, after)["pages"]
    routes = report["routes"]
    assert routes["state"] == ("unavailable" if change.startswith("missing") else "unverified")
    assert not {"lower", "upper", "slow_gate"}.intersection(routes)


def test_a_missing_snapshot_cannot_hide_a_bad_snapshot_on_the_other_side():
    stats, routes = mix(28, 0)
    routes["version"] = True
    for left, right in ((None, routes), (routes, None)):
        result = compare(stats, stats, before_routes=left, after_routes=right)
        assert result["routes"] == {"state": "unverified"}


def _old(stats):
    older = {**stats, "summary_revision": traffic_scope.PAGE_SUMMARY}
    del older["seconds_basis"]
    return older


def test_legacy_page_summaries_are_compared_only_to_their_own_clockless_revision():
    before, after = _cart([503]), _cart([200])
    result = compare(_old(before), _old(after))
    assert result["state"] == "checked" and result["pages"]["GET /cart"]["rate"] == "lower"
    assert result["http"] == compare(before, after)["http"]
    assert compare(before, _old(after))["state"] == "unverified"


def test_elapsed_and_poll_wait_are_both_real_clocks_but_not_interchangeable():
    events = [*pages(30), *_orders()]
    output = KubeResult(True, "\n".join(map(json.dumps, events)))
    elapsed = remediate.observe(
        SimpleNamespace(_run=lambda *_: output), "", min_seconds=0, max_seconds=0, span_from_since=True
    )
    assert elapsed["seconds_basis"] == traffic_scope.ELAPSED
    assert compare(elapsed, elapsed)["state"] == "checked"
    assert compare(elapsed, observe(events))["state"] == "unverified"


@pytest.mark.parametrize(
    "patch",
    [
        {"summary_revision": traffic_scope.PAGE_SUMMARY},
        {"observation_revision": "unsupported"},
        {"seconds_basis": None},
        {"traffic_scope": "other"},
        {"cart_get_5xx": True},
        {"resolved": False},
        {"observation_error": "inconsistent_frontend_window"},
    ],
)
def test_invalid_aggregate_or_fabricated_clock_abstains_on_either_side(patch):
    stats, routes = mix(24, 74)
    for before, after in ((stats, stats | patch), (stats | patch, stats)):
        report = compare(before, after, before_routes=routes, after_routes=routes)
        assert report["state"] == "unverified"


def test_same_monitor_replay_with_different_compositions():
    from scripts.route_mix_repro import run

    report = run()
    assert report["identical_after_aggregates"] and report["source"] == "synthetic_frontend_polls"
    assert "private-" not in json.dumps(report)
    cases = report["cases"]
    _bounds(cases["slow_home"], Fraction(6, 25), Fraction(6, 25), 0, "fail")
    _bounds(cases["slow_cart"], Fraction(37, 2400), Fraction(37, 2400), 0, "pass")
    _bounds(cases["missing_home"], 0, Fraction(6, 25), 24, "unknown")
    last = cases["one_error"]
    assert last["pages"]["GET /"] == {"before": [1, 24], "after": [1, 2], "rate": "more_than_double"}
    assert last["http"]["before_slow"] == [23, 30] and last["http"]["after_slow"] == [1, 30]
    assert last["http"]["improved"] and not last["http"]["after_recovered"]
