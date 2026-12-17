"""Can one batch satisfy the rank summary used to accept a repair? Synthetic logs only."""

from itertools import product
from math import nextafter

import pytest
from test_observation_integrity import completed, observe

from triage import observation_stats, remediate, repair_evidence, traffic_scope

_SIZES = (30, 41, 49, 50, 99, 100, 101, 250)
_ORDERS = (1, 2, 3, 4)
_CASES = ("clean", "tie", "fraction", "slow_center", "slow_tail", "slow_order")
_VALID = {"clean", "tie", "fraction"}


def _pair(n, k, case):
    before = observe(completed("failed", 500), home=n - 1)
    ms = {"tie": 179.5, "fraction": 12.25}.get(case, 12)
    after = observe(*(completed(str(i), ms=ms) for i in range(k)), home=n - k, home_ms=ms)
    if case == "slow_center":
        after.update(p50_ms=200, p90_ms=200, p99_ms=200)
    elif case == "slow_tail":
        after.update(p99_ms=181)
    elif case == "slow_order":
        after.update(checkout_p50_ms=195)
    return before, after


def _accepted(before, after):
    record = {
        "scenario": "synthetic",
        "before": before,
        "steps": [{"n": 1, "operation": "example", "improved": True, "observation": after}],
        "resolved": True,
        "outcome": "resolved",
    }
    return {
        "current": observation_stats.current(after, traffic_scope.POLL_WAIT),
        "reliable": remediate.reliable_observation(after),
        "improved": remediate.improved(before, after),
        "complete": repair_evidence.complete_fix(record, "synthetic"),
    }


@pytest.mark.parametrize(("n", "k", "case"), list(product(_SIZES, _ORDERS, _CASES)))
def test_an_impossible_summary_cannot_supply_a_successful_repair_or_teaching_record(n, k, case):
    before, after = _pair(n, k, case)
    assert after["resolved"] and after["slow_180ms"] == 0
    assert set(_accepted(before, after).values()) == {case in _VALID}


def test_the_two_global_ranks_at_the_same_position_cannot_disagree():
    ok = observe(completed("one"), home=0)
    assert remediate.reliable_observation(ok)
    assert not remediate.reliable_observation(dict(ok, p99_ms=13))


def test_the_two_checkout_centers_must_be_distinct_rows_at_the_right_positions():
    row = observe(completed("a", ms=10.5), completed("b", ms=12.5), home=0)
    assert row["checkout_p50_ms"] == 11.5
    assert remediate.reliable_observation(row)
    assert not remediate.reliable_observation(dict(row, checkout_p50_ms=13))


@pytest.mark.parametrize(
    "ms",
    [0, 0.5, 1.5, nextafter(180.0, 0.0), 180.0, 180.5, 181.5, 2**52 - 0.5, 2**52, 2**53, nextafter(2**63, 0.0)],
)
def test_actual_fractional_and_large_durations_do_not_require_a_renderable_summary(ms):
    for k in (1, 2, 3):
        row = observe(*(completed(str(i), ms=ms) for i in range(k)), home=0)
        assert remediate.reliable_observation(row)


@pytest.mark.parametrize("older", [True, False])
def test_versioned_archives_used_arithmetic_checkout_medians_too(older):
    good = observe(completed("ok"), home=29)
    good.pop("seconds_basis")
    good["summary_revision"] = traffic_scope.PAGE_SUMMARY
    if older:
        good["summary_revision"] = traffic_scope.PREVIOUS_SUMMARY
        good["observation_revision"] = traffic_scope.PREVIOUS_OBSERVATION
        good = {k: v for k, v in good.items() if "_get_" not in k}
    assert remediate.reliable_observation(good)
    assert not remediate.reliable_observation(dict(good, p99_ms=181))
    assert remediate.reliable_observation({"requests": 30, "resolved": True, "p99_ms": 181})
