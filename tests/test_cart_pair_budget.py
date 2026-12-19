"""Independent checks of the finite order set and suffix assumptions."""

from itertools import permutations

from scripts import cart_pair_budget as case
from triage.log_time import timestamp_ns


def test_orders_cover_every_merge_preserving_fixed_completions():
    legal = set(case.orders())
    # All labelled interleavings modulo permutation of the three completions.
    assert len(legal) == len(list(case.orders())) == 280
    for order in legal:
        assert sorted(order) == list(range(9))
        for a, b, c in ((0, 1, 2), (3, 4, 5), (6, 7, 8), (2, 5, 8)):
            assert order.index(a) < order.index(b) < order.index(c)
    # Every order can also be obtained by choosing nine request labels
    # in sequence and assigning the next event of that request.
    labels = set(permutations((0, 0, 0, 1, 1, 1, 2, 2, 2)))
    actual = {tuple(e // 3 for e in order) for order in legal}
    assert {
        items for items in labels if items[::-1].index(2) < items[::-1].index(1) < items[::-1].index(0)
    } == actual


def test_same_completions_and_durations_across_every_order():
    first = None
    for order in case.orders():
        rows = list(case._records(order))
        stamps = [timestamp_ns(t) for t, _ in rows]
        assert stamps == sorted(set(stamps))
        assert len({n // 1_000_000 for n in stamps}) == 1
        done = [r for _, r in rows if r["message"] == "request complete"]
        assert all(r["http.resp.took_ms"] == 0 for r in done)
        first = first or done
        assert done == first


def test_minimum_for_pairs_is_distinct_from_minimum_for_all_starts():
    for cap, expected in ((6, 90), (7, 210), (8, 280), (9, 280)):
        kept = [{s for s in order[-cap:]} for order in case.orders()]
        assert sum({1, 2, 4, 5, 7, 8} <= rows for rows in kept) == expected
        assert sum({0, 3, 6} <= rows for rows in kept) == (280 if cap == 9 else 0)
    assert 1 not in case._SERIAL[-7:] and 1 in case._INTERLEAVED[-6:]
