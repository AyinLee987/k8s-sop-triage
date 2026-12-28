"""Frozen checkout probes, checked by independent enumeration of feasible timelines."""

from itertools import combinations_with_replacement, product

import pytest

from scripts import checkout_probe_scope as scope

BASE = {
    "lines": frozenset(),
    "client": frozenset({"totals"}),
    "checkout": frozenset("RS"),
    "all": frozenset("ERS"),
}
BOUNDARIES = (
    ("RS", "ERS"),
    ("RS", "RS"),
    ("RS", "RS"),
    ("RS", "RS"),
    ("", "RS"),
    ("", "RS"),
    ("E", "ERS"),
    ("", "RS"),
)
GRID = (0, 100, 200)
EARLY = (
    "redis_send",
    "redis_start",
    "redis_end",
    "redis_recv",
    "store_return",
    "work_done",
)
ORDER = (
    "cart_begin",
    "cart_entry",
    "start",
    *EARLY,
    "E",
    "cart_send",
    "cart_recv",
    "R",
    "S",
    "mail_send",
    "mail_recv",
    "end",
    "mail_end",
)


def samples(k):
    return {row for row in product((0, 200 // k), repeat=4) if sum(row) == 200}


@pytest.mark.parametrize("k,n", [(1, 4), (2, 6)])
def test_patterns_exhaust_each_group_exactly_once(k, n):
    patterns = list(scope.patterns(k))
    assert len(patterns) == n
    assert set(patterns) == samples(k)


def test_frozen_plan_boundaries():
    plans = scope.plans()
    assert len(plans) == 20
    for name, fields in BASE.items():
        assert plans[name] == fields
    for number, (strict, wide) in enumerate(BOUNDARIES, 1):
        assert plans[f"{number}-strict"] & set("ERS") == set(strict)
        assert plans[f"{number}-wide"] & set("ERS") == set(wide)
    assert "work_done" in plans["1-strict"]
    assert "cart_send" in plans["2-strict"]
    assert "store_return" in plans["5-strict"]
    assert "cart_entry" in plans["7-strict"]
    assert plans["5-strict"] == plans["8-strict"]


@pytest.mark.parametrize("bad", [0, 3, 1.0, True, "2"])
def test_wrong_pattern_group_is_rejected(bad):
    with pytest.raises(ValueError):
        scope.patterns(bad)


def projections(row, view):
    # Every fixed event lies on this grid. For an order-feasible common
    # placement we can slide intermediate points left to the nearest boundary.
    # Client totals can always be padded to 200 ms independently at each end.
    a, b, _, d = row
    r, s = a + b, 200 - d
    points = sorted(set(view) - {"totals"})
    result = set()
    for send, recv in combinations_with_replacement(GRID, 2):
        if not a <= send <= recv <= r:
            continue
        for outgoing, incoming in combinations_with_replacement(GRID, 2):
            if not s <= outgoing <= incoming:
                continue
            times = {
                "start": 0,
                "E": a,
                "R": r,
                "S": s,
                "end": 200,
                "cart_send": send,
                "cart_recv": recv,
                "mail_send": outgoing,
                "mail_recv": incoming,
            }
            # All probes through the storage return can jointly be zero in
            # both histories, so they cannot separate a pair on their own.
            times.update(dict.fromkeys(("cart_entry", *EARLY), 0))
            result.add(tuple(times[key] for key in points))
    return result


def check_bounds(t, row):
    moments = [t[key] for key in ORDER]
    assert moments == sorted(moments)
    a, b, c, d = row
    assert (t["start"], t["E"], t["R"], t["S"], t["end"]) == (
        0,
        a,
        a + b,
        a + b + c,
        200,
    )
    assert t["end"] - t["S"] == d


def totals(t):
    return t["R"] - t["cart_begin"], t["mail_end"] - t["S"]


@pytest.mark.parametrize("k", [1, 2])
def test_independent_oracle_checks_each_frozen_plan_in_both_orders(k):
    rows = samples(k)
    views = set(scope.plans().values())
    for view in views:
        feasible = {row: projections(row, view) for row in rows}
        for left, right in product(rows, repeat=2):
            pair = scope.witness(left, right, view)
            assert (pair is None) == feasible[left].isdisjoint(feasible[right]), (
                view,
                left,
                right,
            )
            if pair is None:
                continue
            lt, rt = pair
            check_bounds(lt, left)
            check_bounds(rt, right)
            assert scope.observe(lt, view) == scope.observe(rt, view)
            assert all(lt[key] == rt[key] for key in view - {"totals"})
            if "totals" in view:
                assert totals(lt) == totals(rt)


def test_two_client_durations_can_hide_opposing_waits_outside_the_log_lines():
    a, d = (200, 0, 0, 0), (0, 0, 0, 200)
    view = BASE["client"]
    left, right = scope.witness(a, d, view)
    assert totals(left) == totals(right)
    assert left["mail_end"] - left["end"] >= 200
    assert right["start"] - right["cart_begin"] >= 200
    assert scope.observe(left, view) == scope.observe(right, view)
    assert scope.observe(left, BASE["checkout"]) != scope.observe(
        right, BASE["checkout"]
    )
    for field in ("cart_begin", "mail_end"):
        shifted = dict(left)
        shifted[field] += -1 if field == "cart_begin" else 1
        assert scope.observe(shifted, view) != scope.observe(left, view)
        assert scope.observe(shifted, BASE["all"]) == scope.observe(left, BASE["all"])


def test_equal_packet_times_can_hide_service_return_but_not_when_it_is_measured():
    a, b = (200, 0, 0, 0), (0, 200, 0, 0)
    view = frozenset({"cart_send", "cart_recv", "R", "S"})
    left, right = scope.witness(a, b, view)
    assert left["E"] == left["cart_send"] == right["cart_send"]
    assert right["E"] < right["cart_send"]
    assert scope.witness(a, b, view | {"E"}) is None


@pytest.mark.parametrize("k,pairs,across", [(1, 6, 5), (2, 15, 13)])
def test_checkout_edges_resolve_coarse_waits_but_only_e_splits_a_from_b(
    k, pairs, across
):
    assert scope.stats(k, BASE["checkout"]) == {
        "pairs": pairs,
        "separate": across,
        "unique": 2,
        "across": across,
        "resolved": across,
    }
    assert scope.stats(k, BASE["client"])["separate"] == 0
    assert scope.stats(k, BASE["all"])["separate"] == pairs


def test_minimal_additions_for_lines_and_ambiguous_phrasing():
    plans = scope.plans()
    assert scope.supplements(plans["lines"]) == "ERS"
    assert scope.supplements(plans["client"]) == "ERS"
    assert scope.supplements(plans["1-strict"]) == "E"
    assert scope.supplements(plans["1-wide"]) == "-"
    assert scope.supplements(plans["7-strict"]) == "RS"


@pytest.mark.parametrize(
    "bad", [(0, 0, 0), (1, 0, 0, 200), (-1, 1, 0, 200), (True, 99, 100, 0)]
)
def test_reject_invalid_profile(bad):
    with pytest.raises(ValueError):
        scope.witness(bad, (0, 0, 0, 200), BASE["lines"])


def test_observe_rejects_clock_reversal_and_unknown_marker():
    times = dict(zip(ORDER, range(len(ORDER)), strict=True))
    with pytest.raises(ValueError):
        scope.observe(times | {"cart_recv": times["cart_send"] - 1}, BASE["lines"])
    with pytest.raises(ValueError):
        scope.observe(times, frozenset({"unknown"}))


def test_unknown_probe_rejected_before_an_early_distinction():
    with pytest.raises(ValueError, match="unknown probe"):
        scope.witness(*scope.patterns(1)[:2], {"E", "typo"})


def test_published_comparison():
    import csv
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_PROBE_SCOPE.csv"
    with source.open(encoding="utf8", newline="") as stream:
        assert list(csv.DictReader(stream)) == [
            {k: str(v) for k, v in row.items()} for row in scope.rows()
        ]
