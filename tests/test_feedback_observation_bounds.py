"""Brute-force right-side reassignments on synthetic visibility and pass indicators."""

from itertools import combinations_with_replacement, permutations, product

import pytest

from triage.feedback_observation_bounds import bounds


def _orders(layout):
    # Reject every global permutation that crosses either boundary. Keep the right
    # observation and right result together, even when the observation was absent.
    return [
        order
        for order in permutations(range(len(layout)))
        if all(layout[i] == layout[j] for i, j in enumerate(order))
    ]


def _enumerate(rows, orders):
    observed = sum(left and right for _, _, left, right, _, _ in rows)
    sizes, deltas = [], []
    for order in orders:
        paired = [(rows[i][4], rows[j][5]) for i, j in enumerate(order) if rows[i][2] and rows[j][3]]
        sizes.append(len(paired))
        if len(paired) == observed and paired:
            deltas.append(sum(right - left for left, right in paired))
    return {
        "both_min": min(sizes),
        "both_max": max(sizes),
        "observed_both": observed,
        "net_min": min(deltas, default=None),
        "net_max": max(deltas, default=None),
    }


@pytest.mark.parametrize("size", [1, 2, 3, 4])
def test_every_single_block_up_to_four_repeats(size):
    layout = [("Q", "a")] * size
    orders = _orders(layout)
    # Permuting whole rows together leaves the problem unchanged. Include every
    # multiset of all 16 row types, even when a passing run has no observation.
    for outcomes in combinations_with_replacement(product((False, True), repeat=4), size):
        rows = [("Q", "a", *values) for values in outcomes]
        assert bounds(rows) == _enumerate(rows, orders), rows


@pytest.mark.parametrize("second", [("Q", "b"), ("R", "a")])
def test_interleaved_blocks_exhaust_all_visibility_and_visible_outcome_pairs(second):
    layout = [("Q", "a"), second] * 2
    orders = _orders(layout)
    states = [(False, False), (True, False), (True, True)]
    choices = [(a, b, x, y) for (a, x), (b, y) in product(states, repeat=2)]
    for first, other in product(combinations_with_replacement(choices, 2), repeat=2):
        cases = (first[0], other[0], first[1], other[1])
        rows = [(*slot, *flags) for slot, flags in zip(layout, cases, strict=True)]
        assert bounds(rows) == _enumerate(rows, orders), rows


def test_three_blocks_with_required_and_optional_overlap():
    # Two blocks always overlap at least once. The third can drop out. Try
    # every possible grade on the ten visible runs for the same eight pairs.
    slots = [
        ("Q", "a", True, True),
        ("R", "a", True, False),
        ("Q", "b", True, True),
        ("Q", "a", True, True),
        ("R", "a", False, True),
        ("Q", "b", False, False),
        ("Q", "a", False, False),
        ("R", "a", True, True),
    ]
    orders = _orders([row[:2] for row in slots])
    assert len(orders) == 72
    for outcomes in product((False, True), repeat=10):
        grades = iter(outcomes)
        rows = [
            (sid, condition, a, b, a and next(grades), b and next(grades)) for sid, condition, a, b in slots
        ]
        assert bounds(rows) == _enumerate(rows, orders), rows


def test_global_count_can_move_between_blocks_and_reverse_the_sign():
    # Initially only the first block contributes, with a gain. Swapping both
    # blocks makes only the second contribute, with a loss. No run crosses blocks.
    rows = [
        ("Q", "a", True, True, False, True),
        ("R", "b", True, False, True, True),
        ("Q", "a", False, False, True, False),
        ("R", "b", False, True, False, False),
    ]
    assert bounds(rows) == {"both_min": 0, "both_max": 2, "observed_both": 1, "net_min": -1, "net_max": 1}


def test_six_slots_with_a_gain_overall_and_a_loss_in_the_observed_overlap():
    # Six paired runs. The full sample gains two passes. Holding the overlap
    # at two still allows a gain, a tie or a loss by changing the pairing.
    rows = [("Q", "a", i in {1, 2, 3}, i in {1, 2, 4}, i in {1, 2}, i in {2, 3, 4, 5}) for i in range(1, 7)]
    expected = {"both_min": 0, "both_max": 3, "observed_both": 2, "net_min": -1, "net_max": 1}
    assert _enumerate(rows, _orders([row[:2] for row in rows])) == expected
    assert bounds(rows) == expected


def test_empty_overlap_stays_unscored_even_when_a_different_pairing_would_be_nonempty():
    rows = [("Q", "a", True, False, False, True), ("Q", "a", False, True, False, True)]
    assert bounds(rows) == {"both_min": 0, "both_max": 1, "observed_both": 0, "net_min": None, "net_max": None}


def test_only_jointly_visible_passes_can_change_the_net_difference():
    rows = [("Q", "a", True, True, True, False)] * 7 + [("R", "a", False, True, False, True)] * 8
    expected = {"both_min": 7, "both_max": 7, "observed_both": 7, "net_min": -7, "net_max": -7}
    assert bounds(rows) == expected
    swapped = [(sid, cond, b, a, y, x) for sid, cond, a, b, x, y in reversed(rows)]
    assert bounds(swapped) == {**expected, "net_min": 7, "net_max": 7}


@pytest.mark.parametrize("bad", [None, 0, 1, 1.0, "false", []])
@pytest.mark.parametrize("field", range(4))
def test_reject_non_boolean_values_even_outside_the_overlap(bad, field):
    flags = [False] * 4
    flags[field] = bad
    with pytest.raises(ValueError):
        bounds([("Q", "a", True, True, False, False), ("Q", "b", *flags)])


def test_no_pairs_is_an_input_error():
    with pytest.raises(ValueError):
        bounds([])
