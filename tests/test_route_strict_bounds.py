"""Joint checks of public route extrema, rounded global ranks, and strict counts."""

from itertools import combinations_with_replacement
from math import inf, nextafter

import pytest
from test_route_review import ONLY, case, update, view
from test_route_snapshot import done, poll

from triage import checkout_cross, route_prompt, route_snapshot


def _sample(orders, home, cart=()):
    groups = (("POST /cart/checkout", orders), ("GET /", home), ("GET /cart", cart))
    events = [
        done(f"{j}-{i}", path, ms) for j, (path, times) in enumerate(groups) for i, ms in enumerate(times)
    ]
    sample = poll(*events)
    table = route_snapshot.capture(*sample)
    stats, matrix = sample[0], checkout_cross.count(sample[1])
    routes = table["routes"]
    assert route_snapshot.strict_compatible(stats, routes, matrix)
    bounds = route_snapshot.above_180(stats, routes)
    for group, (_, _, actual) in matrix.items():
        low, high = bounds[group]
        assert 0 <= low <= actual <= high <= sum(matrix[group])
    return stats, table, bounds


def test_order_below_p50_cannot_help_cover_that_rank_even_if_it_exceeds_180():
    raw, actual = case(ONLY.replace("≥", ">"), (200,), (50, 300, 400))
    update(raw, raw["result"].replace("boutique/Deployment/checkoutservice", "checkoutservice"))
    stats = raw["before"]
    assert stats["p50_ms"] == 300 and route_prompt.compatible(raw, stats, actual)
    # Both remaining high slots must come from the cart. Merely checking
    # that two requests exceed 180 would mistakenly count the order.
    stale = {"checkout": [0, 0, 1], "other": [1, 1, 1]}
    assert checkout_cross.valid(stale, stats)
    assert not route_prompt.compatible(raw, stats, stale)
    assert view(raw, stale)[1:] == (None, None)
    public, _, preview = view(raw)
    assert public["facts"]["gt_others"] == [2, 2]
    assert "2 笔来自其他接口" in preview["fields"][0]["after"]


def test_two_individually_possible_strict_counts_can_be_jointly_impossible():
    stats, table, bounds = _sample((1, 100, 150, 180, 320, 400), (180, 300, 310, 320, 330, 340, 400), (200,))
    assert stats["p50_ms"] == 310 and bounds == {"checkout": (1, 3), "other": (6, 7)}
    # Seven requests have to reach the 310 ms rank. The 200 ms cart
    # request already occupies one of the seven purported strict slots.
    matrix = {"checkout": [3, 2, 1], "other": [0, 2, 6]}
    assert checkout_cross.valid(matrix, stats)
    routes = table["routes"]
    assert not route_snapshot.strict_compatible(stats, routes, matrix)
    assert route_snapshot.strict_compatible(stats, routes, matrix | {"other": [0, 1, 7]})
    assert route_snapshot.strict_compatible(stats, routes, matrix | {"checkout": [3, 1, 2]})


def test_global_ranks_cannot_split_the_even_median_into_incompatible_halves():
    stats, table, _ = _sample((1, 180, 250, 300), [1] * 4, [220] * 3)
    assert stats["checkout_p50_ms"] == 215 and stats["p90_ms"] == 250
    # The two middle orders would have to be at least 209.5 and 249.5 ms.
    assert not route_snapshot.validate(stats | {"p50_ms": 210}, table)


def test_one_flexible_request_cannot_fill_two_different_global_ranks():
    # Split the cart into two constant routes so the four 250 ms readings
    # must all fit strictly between ranks 5 and 9.
    sample = poll(
        *(done(i, "GET /", ms) for i, ms in enumerate((150, 210, 400))),
        *(done(i + 3, "GET /cart", 250) for i in range(4)),
        *(done(i + 7, "POST /cart", 1) for i in range(4)),
    )
    stats, table = sample[0], route_snapshot.capture(*sample)
    assert stats["p50_ms"] == 210
    assert not route_snapshot.validate(stats | {"p90_ms": 300}, table)


def test_extrema_alone_do_not_prove_a_float_crosses_the_threshold():
    stats, table, bounds = _sample((1, nextafter(100, inf), 180, 300), ())
    assert stats["checkout_p50_ms"] == 140 and bounds["checkout"] == (1, 1)
    other = {"checkout": [2, 0, 2], "other": [0, 0, 0]}
    assert checkout_cross.valid(other, stats)
    assert not route_snapshot.strict_compatible(stats, table["routes"], other)
    # The same mean really can round to 140 if the smaller rank is exactly 100.
    _sample((1, 100, nextafter(180, inf), 300), ())


@pytest.mark.parametrize("size", range(1, 7))
def test_strict_projection_contains_real_odd_and_even_samples(size):
    levels = (nextafter(100, inf), nextafter(180, 0), 180, nextafter(180, inf), 181)
    for orders in combinations_with_replacement(levels, size):
        _sample(orders, (1, 180, 185, 200), (180, nextafter(180, inf), 300))


@pytest.mark.parametrize("edge", [0.0, 179.5, 180.5, 181.5, 2**52, 2**53, 2**62])
def test_rank_bands_accept_float_rounding_at_ties_and_repr_boundaries(edge):
    values = (nextafter(edge, 0), float(edge), nextafter(edge, inf))
    for value in values:
        _sample((value, value), (value,))


def test_impossible_rounded_odd_integer_above_float_precision():
    stats, table, _ = _sample((), (1, 2**53, 2**54))
    assert not route_snapshot.validate(stats | {"p50_ms": 2**53 + 1}, table)
