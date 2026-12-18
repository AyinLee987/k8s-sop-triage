"""Never summarize reused Service data as a current two-sided check."""

from itertools import product

import pytest
from cart_recovery_change import trial
from test_cart_recovery_assist import _ROUTES, CART, _trial, flow
from test_service_decision import _batch, _pair


@pytest.mark.parametrize(
    "reason,old,current,reverse",
    tuple(product(_ROUTES, ["aligned", "selector"], ["aligned", "selector"], [True, False])),
)
def test_observation_basis_survives_an_invisible_selector_change(reason, old, current, reverse):
    cached = trial(reason, old, current, False, reverse)
    assert cached.comparison == flow.Comparison("mixed", (1,), (4,))
    assert cached.offered == 2
    fresh = trial(reason, old, current, True, reverse)
    assert fresh.comparison == flow.Comparison("same_batch", (4,), (5,), current == "aligned")
    assert fresh.offered == 3
    blocked = trial(reason, old, current, True, reverse, fixed=True)
    assert blocked.comparison == flow.Comparison("incomplete", (), (4,))
    assert blocked.offered == 2
    assert blocked.check.summary["window"]["blocked_by_prior"] == ["service"]


@pytest.mark.parametrize(
    "mode,match",
    [
        ("aligned", True),
        ("selector", False),
        ("unknown_ready", None),
        ("slice_port", False),
        ("service_target", False),
    ],
)
def test_matching_ports_do_not_substitute_for_a_matching_selector(mode, match):
    res, _, _ = _trial([CART], mode=mode)
    assert res.comparison == flow.Comparison("same_batch", (3,), (4,), match)


def test_old_complete_observations_are_not_freshened_by_a_log_read():
    prior = _batch(*(_pair(side, service="cartservice") for side in ("service", "slice")))
    result, _, _ = _trial([CART], prior=prior)
    assert result.offered == 1 and result.comparison == flow.Comparison("prior", (1,), (2,))


@pytest.mark.parametrize("budget", [0, 1, 2])
def test_incomplete_comparison_never_reports_a_match(budget):
    result, _, _ = _trial([CART], budget=budget)
    assert result.comparison.matches is None
    assert result.comparison.basis in ("unavailable", "incomplete")


@pytest.mark.parametrize("change", ["need", "unverified", "pending", "slice_basis"])
def test_do_not_use_a_conflicted_snapshot(change):
    result, _, _ = _trial([CART])
    values = {"need": "conflict", "unverified": ["slice"], "pending": ["service"], "slice_basis": None}
    result.check.summary[change] = values[change]
    assert result.comparison == flow.Comparison("review", (3,), (4,))
