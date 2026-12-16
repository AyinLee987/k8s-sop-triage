"""Enumerate synthetic deletions, then price the surviving inputs independently."""

from fractions import Fraction
from itertools import product

import pytest

from triage.cache_sensitivity import bounds


def _oracle(parts, cached_bp, loss_bp):
    price = Fraction(cached_bp, 10_000)
    loss = Fraction(loss_bp, 10_000)
    original = sum(c * price + u for c, u, _ in parts)
    choices = []
    for cached, uncached, removed in parts:
        # Enumerate both deletion counts; do not infer extremal allocations.
        choices.append(
            [
                (cached - a, uncached - b)
                for a in range(cached + 1)
                for b in range(uncached + 1)
                if a + b == removed
            ]
        )
    savings = []
    for survivors in product(*choices):
        hits = sum(c for c, _ in survivors) * (1 - loss)
        misses = sum(c + u for c, u in survivors) - hits
        savings.append(original - (hits * price + misses))
    return min(savings), max(savings)


def _actual(parts, cached_bp, loss_bp):
    result = bounds(parts, cached_bp=cached_bp, loss_bp=loss_bp)
    low, high = result["min_saved"], result["max_saved"]
    assert type(low) is type(high) is Fraction
    return low, high


def test_exhaustive_small_segments_and_every_feasible_deletion_count():
    segments = [(c, u, r) for c in range(3) for u in range(3) for r in range(c + u + 1)]
    for segment, price, loss in product(segments, [0, 1, 3333, 10_000], [0, 1, 7777, 10_000]):
        assert _actual([segment], price, loss) == _oracle([segment], price, loss), (segment, price, loss)
    for first, second in product(segments, repeat=2):
        parts = [first, second]
        assert _actual(parts, 2301, 4507) == _oracle(parts, 2301, 4507), parts


def test_multiple_segments_with_fractional_loss_are_priced_before_rounding():
    parts = [(2, 4, 3), (3, 2, 2), (1, 1, 1), (2, 0, 0)]
    expected = _oracle(parts, 1234, 5678)
    assert expected[0] < expected[1]
    assert _actual(parts, 1234, 5678) == _actual(parts[::-1], 1234, 5678) == expected


def test_equal_totals_do_not_allow_moving_deletions_between_segments():
    # Each design starts with four hits and four misses and removes four inputs.
    cached_only = [(4, 0, 4), (0, 4, 0)]
    uncached_only = [(4, 0, 0), (0, 4, 4)]
    pooled = [(4, 4, 4)]
    low, high = _actual(pooled, 1000, 1000)
    assert (low, high) == (Fraction(2, 5), Fraction(91, 25))
    assert _actual(cached_only, 1000, 1000) == (low, low)
    assert _actual(uncached_only, 1000, 1000) == (high, high)


def test_lost_hits_can_cost_more_than_the_removed_input():
    assert _actual([(100, 0, 10)], 1000, 1000) == (Fraction(-71, 10),) * 2
    assert _actual([(1, 0, 0)], 0, 1) == (Fraction(-1, 10_000),) * 2


def test_equal_prices_free_hits_and_total_cache_loss():
    parts = [(3, 2, 2), (2, 3, 1)]
    assert _actual(parts, 10_000, 7319) == (3, 3)
    assert _actual(parts, 0, 0) == (0, 3)
    assert _actual(parts, 0, 10_000) == (-2, -2)
    assert _actual(parts, 4000, 10_000) == (0, 0)


@pytest.mark.parametrize(
    "parts",
    [None, [], [None], [(1, 2)], [(1, 1, 1, 1)], [(0, 0, 1)], [(2, 3, 6)], [(0, 0, 0), (2, 1, 4)]],
)
def test_invalid_or_infeasible_deletions(parts):
    with pytest.raises(ValueError):
        bounds(parts, cached_bp=0, loss_bp=0)


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("bad", [-1, False, True, 1.0, "1", None])
def test_all_segment_counts_require_nonnegative_integers(position, bad):
    segment = [1, 1, 1]
    segment[position] = bad
    with pytest.raises(ValueError):
        bounds([(1, 1, 1), tuple(segment)], cached_bp=1000, loss_bp=5000)


@pytest.mark.parametrize("field", ["cached_bp", "loss_bp"])
@pytest.mark.parametrize("bad", [-1, 10_001, True, False, 0.0, "100", None])
def test_basis_points_require_integers_in_range(field, bad):
    options = {"cached_bp": 0, "loss_bp": 0}
    options[field] = bad
    with pytest.raises(ValueError):
        bounds([(1, 1, 1)], **options)


def _scenarios(runs, price, losses, extra=0):
    from triage.cache_sensitivity import scenarios

    return scenarios(runs, cached_bp=price, loss_points=losses, extra_per_run=extra)


def test_loss_thresholds_bracket_the_first_costlier_outcomes():
    # Removing two hits saves one unit and risks two. Removing two misses
    # saves two and risks three. Check the exact tie and both sides of each.
    parts = [(6, 2, 2)]
    losses = [10_000, 6667, 6666, 5001, 5000, 4999, 0, 5000]
    result = _scenarios([parts], 5000, losses)
    assert result["break_even_loss_pct_min"] == 50
    assert result["break_even_loss_pct_max"] == 66.666667
    assert [s["loss_bp"] for s in result["scenarios"]] == sorted(set(losses))
    for item in result["scenarios"]:
        low, high = _oracle(parts, 5000, item["loss_bp"])
        assert item["saved_min"] == float(low) and item["saved_max"] == float(high)
        assert item["input_saving_pct_min"] == round(float(100 * low / 5), 6)
        assert item["input_saving_pct_max"] == round(float(100 * high / 5), 6)
        assert item["changed_runs_always_cheaper"] == int(low > 0)
        assert item["changed_runs_always_costlier"] == int(high < 0)


def test_one_recheck_per_changed_run_and_no_lost_hits_for_unchanged_runs():
    changed = [[(2, 0, 1), (1, 0, 1), (4, 0, 0)], [(0, 2, 2), (0, 1, 1)]]
    unchanged = [(100, 3, 0)]
    losses = [0, 3999, 4000, 4001, 10_000]
    active = _scenarios(changed, 2500, losses, extra=1)
    full = _scenarios([*changed, unchanged], 2500, losses, extra=1)
    assert full["runs"] == 3 and full["changed_runs"] == 2 and full["removed"] == 5
    assert full["baseline_input_cost"] == 32.75
    assert full["break_even_loss_pct_min"] == full["break_even_loss_pct_max"] == 40
    # Both active runs pay once. One always saves two units and the other
    # always loses at least half a unit, including when the sum breaks even.
    for a, b in zip(active["scenarios"], full["scenarios"], strict=True):
        expected = sum(_oracle(run, 2500, a["loss_bp"])[0] - 1 for run in changed)
        assert a["saved_min"] == a["saved_max"] == b["saved_min"] == b["saved_max"] == float(expected)
        assert b["input_saving_pct_min"] == round(float(100 * expected / Fraction(131, 4)), 6)
        assert b["changed_runs_always_cheaper"] == b["changed_runs_always_costlier"] == 1


def test_no_removals_have_no_break_even_point_or_cost_even_with_large_overhead():
    result = _scenarios([[(9, 0, 0)], [(1, 1, 0)]], 2000, [0, 10_000], extra=100)
    assert result["changed_runs"] == result["removed"] == 0
    assert result["break_even_loss_pct_min"] is result["break_even_loss_pct_max"] is None
    for item in result["scenarios"]:
        assert item["saved_min"] == item["saved_max"] == 0
        assert item["input_saving_pct_min"] == item["input_saving_pct_max"] == 0
        assert item["changed_runs_always_cheaper"] == item["changed_runs_always_costlier"] == 0


def test_free_hits_only_have_no_percentage_denominator_even_when_losing_money():
    result = _scenarios([[(2, 0, 1)]], 0, [0, 10_000])
    assert result["baseline_input_cost"] == 0
    assert result["break_even_loss_pct_min"] == result["break_even_loss_pct_max"] == 0
    for item, saved in zip(result["scenarios"], (0, -1), strict=True):
        assert item["saved_min"] == item["saved_max"] == saved
        assert item["input_saving_pct_min"] is item["input_saving_pct_max"] is None


@pytest.mark.parametrize(
    "part,price,extra,low,high",
    [
        ((2, 0, 2), 0, 0, 100, 100),  # all hits removed, no risk on remaining input
        ((3, 2, 2), 0, 1, None, 33.333333),
        ((3, 2, 2), 5000, 1, 0, 66.666667),
        ((3, 2, 2), 5000, 0, 100, 100),  # positive savings at full loss
        ((3, 2, 2), 10_000, 2, 100, 100),  # break even at every loss rate
        ((3, 2, 2), 10_000, 3, None, None),
    ],
)
def test_thresholds_when_one_or_both_extremes_cannot_recover_overhead(part, price, extra, low, high):
    result = _scenarios([[part]], price, [0, 10_000], extra)
    assert result["break_even_loss_pct_min"] == low
    assert result["break_even_loss_pct_max"] == high
    for item in result["scenarios"]:
        minimum, maximum = _oracle([part], price, item["loss_bp"])
        assert item["saved_min"] == float(minimum - extra)
        assert item["saved_max"] == float(maximum - extra)
        assert item["changed_runs_always_cheaper"] == int(minimum > extra)
        assert item["changed_runs_always_costlier"] == int(maximum < extra)


@pytest.mark.parametrize("losses,extra", [([], 0), ([0, False], 0), ([10_001], 0), ([0], True), ([0], -1)])
def test_scenarios_reject_bad_assumptions_even_if_nothing_changes(losses, extra):
    with pytest.raises(ValueError):
        _scenarios([[(1, 1, 0)]], 0, losses, extra)
