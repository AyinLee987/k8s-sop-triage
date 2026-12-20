"""Verify capture symmetry and what extra evidence really resolves it."""

from copy import deepcopy
from itertools import permutations

import pytest

from experiments.business import checkout_join as join


def rows():
    return [join.expected(*case) for case in join.CASES]


def test_audited_capture_counts():
    totals = join.summarize(rows())
    assert totals["orders"] == 24
    for label, n, ambiguous in [
        ("parent", 0, 6),
        ("window", 8, 4),
        ("first_receipt", 12, 0),
        ("window_first", 24, 0),
        ("both_receipts", 24, 0),
    ]:
        assert totals["views"][label] == {
            "correct": n,
            "unknown": 24 - n,
            "wrong": 0,
            "identical_pairs": ambiguous,
        }


@pytest.mark.parametrize("shared,layout,slow", join.CASES)
def test_all_arrival_orders_and_both_choices_of_witness(shared, layout, slow):
    batch = join.expected(shared, layout, slow)
    before = deepcopy(batch)
    expected = ("inside", "outside") if slow == 0 else ("outside", "inside")
    for order in permutations(batch["loose"]):
        r = dict(batch, loose=list(order))
        timed = join.project(r, all_calls=True)
        assert all("local" not in v for v in timed["orders"])
        assert join.classify(timed) == (expected if layout == 2 else (None, None))
        for i in (0, 1):
            assert join.classify(join.project(r, all_calls=True, receipts=(i,))) == expected
            half = join.classify(join.project(r, receipts=(i,)))
            assert half[i] == expected[i] and half[1 - i] is None
    assert batch == before


def test_four_rows_alone_do_not_prove_closed_world():
    obs = join.project(rows()[4], all_calls=True, receipts=(0,))
    assert join.classify(obs) == ("inside", "outside")
    for bad in (False, 1, None):
        obs["complete"] = bad
        assert join.classify(obs) == ("inside", None)
        with pytest.raises(ValueError):
            join.placements(obs)


def test_swap_owners_can_leave_even_a_full_time_search_unchanged():
    for i in range(0, 12, 2):
        first, last = rows()[i : i + 2]
        a, b = [join.project(v, all_calls=True) for v in (first, last)]
        assert (a == b) == (join.CASES[i][1] != 2)
        assert join.project(first, receipts=(0,)) != join.project(last, receipts=(0,))


def test_reject_damaged_or_ambiguous_measurements():
    obs = join.project(rows()[0], all_calls=True)
    obs["loose"][2] = obs["loose"][0]
    with pytest.raises(ValueError):
        join.placements(obs)
    for i in range(12):
        batch = rows()
        batch[i]["orders"][0]["local"][1][1] += 1
        with pytest.raises(ValueError):
            join.summarize(batch)
        batch = rows()
        batch[i]["loose"].pop()
        with pytest.raises(ValueError):
            join.summarize(batch)
    with pytest.raises(ValueError):
        join.summarize(rows()[::-1])
