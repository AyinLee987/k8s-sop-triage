"""Strict prefixes and anonymous output for the symptom coverage audit."""

import pytest
from test_monitor_population import _case, _order

from scripts import symptom_arrivals as sa


def closed(*batches, reverse=False, positive=True):
    return [
        *_case(*batches, reverse=reverse, positive=positive),
        {"role": "assistant", "content": "not parsed"},
    ]


@pytest.mark.parametrize("reverse", [True, False])
def test_prefixes_are_complete_and_only_count_a_slow_error_once(reverse):
    slow = _order(1, 180)
    h = closed(
        [slow, slow, _order(2, 179)],
        [_order(3, 400, status=500)],
        [_order(4, 70, status=502)],
        reverse=reverse,
    )
    r = sa.audit("unit", 8, h)
    assert (r["first_slow_non5"], r["first_5xx"], r["first_both"]) == (1, 2, 2)
    assert (r["end_slow_non5"], r["end_5xx"]) == (1, 2)
    assert (r["first_batch_alone"], r["last_slow_non5"], r["last_5xx"]) == (0, 0, 1)
    assert "private" not in repr(r) and "not parsed" not in repr(r)


@pytest.mark.parametrize("reverse", [True, False])
def test_parallel_contradiction_has_no_intermediate_witness(reverse):
    h = closed(
        [_order(1, 200), _order(1, 35), _order(2, 200, status=500)], reverse=reverse
    )
    assert list(sa.series(h)) == [((0, 1), (0, 1))]


def test_withdrawals_and_new_identity():
    h = closed(
        [_order(1, 180), _order(2, 210, status=500)],
        [_order(1, 10), _order(2, 20, status=500)],
        [_order(3, 300)],
    )
    r = sa.audit("unit", 1, h)
    assert r["lost_slow_non5"] == r["lost_5xx"] == 1
    assert r["first_both"] == r["first_batch_alone"] == 1
    assert r["end_5xx"] == 0 and r["end_slow_non5"] == 1


def test_latest_batch_only_does_not_inherit_prior_id_conflicts():
    h = closed([_order(1, 51)], [_order(1, 200), _order(2, 400, status=500)])
    r = sa.audit("unit", 1, h)
    assert not r["first_both"] and r["first_batch_alone"] == 2


def test_incompatible_checkout_status_and_method_are_skipped():
    h = closed(
        [
            _order(1, 200, status=302),
            _order(2, 900, status=404),
            _order(3, 300, method="GET"),
        ]
    )
    assert list(sa.series(h)) == [((0, 0), (0, 0))]


@pytest.mark.parametrize(
    "slow,errors,expected", [(2, 1, 1), (1, 1, 0), (3, 0, 0), (0, 4, 0)]
)
def test_selection_depends_only_on_counts(slow, errors, expected):
    observed = sa.Counts(1, 1)
    row = sa.summary(
        "unit", 1, {"slow": slow, "http_5xx": errors}, [(observed, observed)]
    )
    assert row["primary"] == expected


def test_missing_reply_or_terminal_is_rejected():
    h = closed([_order(1, 180), _order(2, 180)])
    for bad in [h[:-1], h[:-2] + h[-1:]]:
        with pytest.raises(ValueError):
            sa.audit("unit", 1, bad)
