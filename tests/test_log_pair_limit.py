"""Synthetic checks against exhaustive purchases, with no real telemetry."""

from itertools import combinations, product
from random import Random

import pytest

from scripts.log_pair_limit import _maximum, limit
from triage.retained_requests import Request


def _row(page, number, done, error):
    return Request(page, number, done, error, 12.0, 500, False)


def _brute(bodies, requests, n, pool, scope):
    lines = {(p, i): line for p, body in enumerate(bodies) for i, line in enumerate(body.splitlines())}
    first = {(p, i) for p, i in lines if i >= len(bodies[p].splitlines()) - n}
    seeds = first | pool
    witnesses = []
    for row in requests:
        for d, e in product(row.done, row.error):
            pair = {(row.page, d), (row.page, e)}
            if scope == "pool" and not pair <= seeds:
                continue
            if scope == "bridge" and not pair & seeds:
                continue
            witnesses.append((row.number, pair))
    seen = {number for number, pair in witnesses if pair <= first}
    bounds = {}
    for size in range(2 * n + 1):
        for purchase in combinations(sorted(lines.keys() - first), size):
            available = first.union(purchase)
            recovered = {number for number, pair in witnesses if pair <= available} - seen
            text = "\n".join(f"[p{p + 1} l{i + 1}] {lines[p, i]}" for p, i in purchase)
            cost = len(text.encode("utf8"))
            bounds[cost] = max(bounds.get(cost, 0), len(recovered))
    return bounds


@pytest.mark.parametrize("n", [1, 2, 3])
@pytest.mark.parametrize("scope", ["pool", "bridge", "all"])
def test_scope_vs_exhaustive_purchases(n, scope):
    bodies = ("aa\nbbb\nc\ndd\ne", "f\ngg\nhh\ni\nj", "kkk\nl\nm\nn\no")
    requests = (
        _row(0, 0, (1,), (0, 4)),
        _row(0, 1, (2,), (3,)),
        _row(1, 1, (0,), (2,)),
        _row(1, 2, (4,), (1, 3)),
        _row(2, 3, (0,), (1, 2)),
        _row(2, 4, (3,), ()),
    )
    pool = {(0, 1), (1, 0), (1, 1), (2, 1)}
    bounds = _brute(bodies, requests, n, pool, scope)
    for cap in range(max(bounds) + 2):
        expected = max(count for cost, count in bounds.items() if cost <= cap)
        assert limit(bodies, requests, n, cap=cap, pool=pool, scope=scope) == expected


def test_complete_pair_must_fit_including_citations_utf8_and_lf():
    bodies = ("x",) * 9 + ("\n".join(["x"] * 9 + ["\u6674", "e", "tail"]),)
    requests = (_row(9, 0, (9,), (10,)),)
    budget = len("[p10 l10] \u6674\n[p10 l11] e".encode("utf8"))
    assert limit(bodies, requests, 1, cap=budget - 1, pool=set(), scope="all") == 0
    assert limit(bodies, requests, 1, cap=budget, pool=set(), scope="all") == 1


def test_bridge_requires_a_witness_on_the_purchased_page():
    bodies = ("very long error\nanother copy\na", "e\nd\nx")
    requests = (_row(0, 0, (2,), (0, 1)), _row(1, 0, (1,), (0,)))
    # The visible completion on page 1 cannot unlock the cheaper pair on page 2.
    budget = len("[p2 l1] e\n[p2 l2] d")
    assert limit(bodies, requests, 1, cap=budget, pool=set(), scope="all") == 1
    assert limit(bodies, requests, 1, cap=budget, pool=set(), scope="bridge") == 0
    assert limit(bodies, requests, 1, cap=budget, pool={(1, 1)}, scope="bridge") == 1
    assert limit(bodies, requests, 1, cap=budget, pool={(1, 1)}, scope="pool") == 0


def test_pool_seed_must_itself_be_purchased_even_with_a_cheaper_duplicate():
    bodies = ("expensive copy\nx\ny\nlast",)
    requests = (_row(0, 0, (0, 1), (2,)),)
    budget = len("[p1 l2] x\n[p1 l3] y")
    assert limit(bodies, requests, 1, cap=budget, pool={(0, 0)}, scope="bridge") == 0
    assert limit(bodies, requests, 1, cap=budget, pool={(0, 2)}, scope="bridge") == 1


def test_visible_half_is_free_and_completed_number_is_excluded_everywhere():
    bodies = ("e\nd\nx", "e\nd", "w\ny\nz")
    requests = (_row(0, 0, (1,), (0,)), _row(1, 0, (1,), (0,)), _row(2, 1, (2,), (0,)))
    budget = len("[p3 l1] w")
    assert limit(bodies, requests, 2, cap=budget - 1, pool=set(), scope="bridge") == 0
    assert limit(bodies, requests, 2, cap=budget, pool=set(), scope="bridge") == 1
    assert limit(bodies, requests, 2, cap=budget, pool=set(), scope="pool") == 0
    assert limit(bodies, requests, 2, cap=10**25, pool=set(), scope="all") == 1


def test_costlier_one_row_variant_can_free_space_for_another_pair():
    bodies = ("long single row\nd", "e\nd\nx", "e\nd")
    requests = (_row(0, 0, (1,), (0,)), _row(1, 0, (1,), (0,)), _row(2, 1, (1,), (0,)))
    budget = len("[p1 l1] long single row\n[p3 l1] e")
    assert limit(bodies, requests, 1, cap=budget - 1, pool=set(), scope="all") == 1
    assert limit(bodies, requests, 1, cap=budget, pool=set(), scope="all") == 2


def test_optimizer_matches_exhaustive_independent_options():
    rng = Random(62)
    for _ in range(100):
        budget, slots = rng.randrange(1, 70), 2 * rng.randrange(1, 5)
        costs = [(rng.randrange(1, 55), rng.randrange(2, 33)) for _ in range(6)]
        best = 0
        for plan in product((0, 1, 2), repeat=len(costs)):
            if sum(plan) > slots:
                continue
            if sum(costs[i][v - 1] for i, v in enumerate(plan) if v) <= budget:
                best = max(best, len(plan) - plan.count(0))
        assert _maximum(costs, slots, budget) == best


@pytest.mark.parametrize(
    "bad",
    [
        {"requests": (_row(0, 0, (0,), (0,)),)},
        {"requests": (_row(0, 0, (1,), ()), _row(0, 1, (1,), (0,)))},
        {"requests": (_row(0, 0, (1,), ()), _row(0, 0, (0,), (1,)))},
        {"requests": (_row(1, 0, (0,), ()),)},
        {"requests": (_row(0, 0, (0,), (-1,)),)},
        {"requests": (_row(0, 0, (0,), (True,)),)},
        {"pool": {(0, 1)}},
        {"pool": {(-1, 0)}},
        {"pool": {(0, False)}},
        {"cap": -1},
        {"cap": True},
        {"n": 0},
        {"scope": "other"},
    ],
)
def test_invalid_coordinates_even_if_no_pair_could_fit(bad):
    opts = {"bodies": ("d\ne",), "requests": (), "n": 1, "cap": 0, "pool": set(), "scope": "all"}
    with pytest.raises(ValueError, match="invalid retained pair inputs"):
        limit(**(opts | bad))
