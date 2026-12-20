"""Counterexamples preserve observations, including calls with repeated names."""

from dataclasses import replace

import pytest

from experiments.business import checkout_components as lab
from experiments.business import checkout_self_review as prior
from experiments.business import checkout_witness as audit


def test_summary_counts_ordered_and_observationally_distinct_inputs():
    result = audit.audit()
    assert result["ordered"] == {
        "wrong": 18,
        "lucky": 14,
        "supported": 34,
        "newly_provable": 100,
        "unresolved": 146,
    }
    assert result["distinct_inputs"] == 186
    assert result["distinct"] == {
        "supported": 22,
        "newly_provable": 76,
        "old_claim_ambiguous": 14,
        "still_ambiguous": 74,
    }
    assert result["different_planted_leads_same_input"] == 44
    assert result["same_claim_both_right_and_wrong"] == 8


def test_each_order_uses_one_position_assignment_and_one_budget():
    ref, now = prior.pair(5)
    for x in audit.KEYS:
        for y in (*audit.KEYS, None):
            a, b = audit.extreme(ref, y, x), audit.extreme(now, x, y)
            delta = audit.growth(ref, now, (a, b))
            assert sum(delta.values()) == now.paid - ref.paid
            assert delta[x] - delta.get(y, 0) == (
                audit.changes.envelope(ref, True).upper(y, x) + audit.changes.envelope(now, True).upper(x, y)
            )


def test_legacy_field_error_does_not_falsify_the_leader():
    ref, now = prior.pair(1)
    k = lab.OUTSIDE
    lower = (audit.extreme(ref, k, None), audit.extreme(now, None, k))
    upper = (audit.extreme(ref, None, k), audit.extreme(now, k, None))
    assert [audit.growth(ref, now, p)[k] for p in (lower, upper)] == [120, 160]
    assert len(audit.alternatives(ref, now)) == 1
    assert all(lab._leaders(audit.growth(ref, now, p)) == (k,) for p in (lower, upper))


@pytest.mark.parametrize(
    "fault", ["order", "name", "negative", "duration", "boolean", "missing", "positions"]
)
def test_damaged_counterexample_is_rejected(fault):
    _, v = prior.pair(1)
    p = audit.extreme(v)
    calls = list(p.calls)
    positions = p.positions
    if fault == "order":
        calls[1] = (calls[1][0], 1, 44)
    if fault == "name":
        calls[1] = ("Charge", 4, 44)
    if fault == "negative":
        calls[1] = ("GetProduct", 4, 3)
    if fault == "duration":
        calls[0] = ("GetCart", 0, 3)
    if fault == "boolean":
        calls[0] = ("GetCart", False, 4)
    if fault == "missing":
        calls.pop()
    if fault == "positions":
        positions = tuple(reversed(positions))
    with pytest.raises(ValueError):
        audit.replay(v, replace(p, calls=tuple(calls), positions=positions))


def test_tied_leaders_and_no_increase_are_distinct():
    def sample(i):
        return lab.view(lab.expected(1, i, True))

    a, b = sample(0), sample(9)
    for left, right, expected in ((a, b, ("Charge", "GetProduct")), (b, a, ())):
        (p,) = audit.alternatives(left, right)
        assert lab._leaders(audit.growth(left, right, p)) == expected


def test_mismatched_orders_are_rejected():
    with pytest.raises(ValueError):
        audit.alternatives(lab.View(1, 5, ()), lab.View(3, 5, ()))
