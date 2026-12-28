"""Exact, strict support and independent checks for the controlled GET experiment."""

import csv
from itertools import product

import pytest

from scripts import route_delay_sets as r


def test_pinned_success_counts():
    assert r.profile("catalog") == (1, 7, 6, 7, 6, 1, 1, 1)
    assert r.profile("currency") == (10, 2, 2, 3, 0, 0, 0, 0)
    assert r.profile("visible_items") == (9, 5, 4, 5, 0, 0, 0, 0)
    assert r.profile("recommend_self") == (0, 1, 1, 1, 0, 1, 0, 0)
    assert r.profile("list_nested") == (0, 1, 1, 1, 0, 1, 0, 1)
    assert r.profile("direct_catalog") == (1, 6, 5, 6, 6, 0, 1, 0)
    assert r.profile("get_cart") == (1, 1, 1, 1, 0, 0, 0, 0)


@pytest.mark.parametrize(
    "y,u,v,expected",
    [
        ((2, 3, 6), (6, 0, 9), (0, 3, 3), True),
        ((2, 3, 7), (6, 0, 9), (0, 3, 3), False),
        ((0, 4), (1, 1), (0, 1), False),
        ((1, 0), (1, 1), (0, 1), False),
        ((1, 1), (1, 1), (0, 1), False),
        ((2, 3), (2, 3), (4, 6), True),
        ((0, 0), (2, 3), (4, 6), False),
        ((3, 0), (0, 0), (9, 0), True),
        ((3, 0), (0, 0), (0, 0), False),
        ((0, 0), (0, 0), (0, 0), True),
        ((0, 0), (2, 0), (0, 0), False),
        ((3, 0, 1), (0, 0, 3), (7, 0, 0), True),
    ],
)
def test_strict_positivity(y, u, v, expected):
    assert r.fits(y, u, v) == expected
    assert r.fits(y, v, u) == expected


def test_all_small_two_dimensional_supports():
    # Coordinates <= 2 bound nonzero 2x2 determinants and Cramer numerators by 4.
    # Denominator <= 4 also covers a positive split of a collinear pair.
    options = list(product(range(3), repeat=2))
    for u, v in product(options, repeat=2):
        possible = set()
        for i, j, d in product(range(1, 5), repeat=3):
            x, y = (i * a + j * b for a, b in zip(u, v, strict=True))
            if x % d == y % d == 0:
                possible.add((x // d, y // d))
        for y in options:
            assert r.fits(y, u, v) == (y in possible)


@pytest.mark.parametrize(
    "y", [(1, 1, 0), (1, 2, 3, -1), (1, 2, 3, 0.1), (1, 2, True, 1)]
)
def test_no_implicit_imputation(y):
    with pytest.raises(ValueError):
        r.decide(y, "full", "routes")


def test_coarse_mistakes_and_same_shape():
    y = (1, 7, 6, 7)
    assert r.decide(y, "service", "routes") == "yes"
    assert r.decide(y, "method", "routes") == "yes"
    assert r.decide(y, "full", "routes") == "mixed"
    assert (("catalog",), True) in set(r.explanations(y, "full", "routes"))
    assert (("page", "after_detail"), False) in set(r.explanations(y, "full", "routes"))
    assert r.decide((1, 1, 1, 1), "service", "routes") == "no"
    assert r.decide((1, 1, 1, 1), "full", "routes") == "mixed"
    assert r.decide((0, 6, 5, 6), "method", "routes") == "yes"
    assert r.decide((0, 6, 5, 6), "full", "routes") == "mixed"
    assert r.decide((1, 2, 3, 0), "full", "routes") == "incompatible"


def test_one_probe_can_miss_a_nested_problem():
    a, b = map(r.profile, ("list_nested", "recommend_self"))
    assert a[:-1] == b[:-1]
    for view in ("routes", "details", "recommend", "both"):
        assert r.decide(r.project(a, view), "full", view) == "mixed"
    assert r.decide(r.project(a, "catalog_timers"), "full", "catalog_timers") == "yes"
    assert r.decide(r.project(b, "catalog_timers"), "full", "catalog_timers") == "no"


def test_no_loss_from_extra_evidence():
    cases = list(r.cases())
    assert len(set(r.FULL)) == 17
    assert len({name for name, _, _ in cases}) == len(cases) == 426
    for _, delay, truth in cases:
        decisions = {k: r.decide(r.project(delay, k), "full", k) for k in r.VIEWS}
        correct = "yes" if truth else "no"
        assert decisions["catalog_timers"] == correct
        assert set(decisions.values()) <= {correct, "mixed"}
        for start, end in (
            ("carts", "routes"),
            ("routes", "details"),
            ("routes", "recommend"),
            ("details", "both"),
            ("recommend", "both"),
        ):
            assert decisions[start] == "mixed" or decisions[end] == correct


def test_release():
    rows = r.report()
    assert len(rows) == 10
    for row in rows:
        assert sum(row[k] for k in ("yes", "no", "mixed", "incompatible")) == 426
        assert (
            sum(v for k, v in row.items() if k.startswith("obs_"))
            == row["observations"]
        )
        assert row["wrong"] <= row["unsafe"]
    with r.SHEET.open(encoding="utf-8", newline="") as f:
        assert list(csv.DictReader(f)) == [
            {k: str(v) for k, v in row.items()} for row in rows
        ]
