"""Synthetic timestamps for R151. No cluster or recorded checkout data."""

from copy import deepcopy

import pytest

from scripts.checkout_clock_bounds import LIMIT, bounds, classify

MS = 1_000_000
RPC = 200 * MS
M1 = 10**16 + 1
CLOCK = [0, 0, M1, M1 + RPC, RPC, 0]
MARK = [0, 10 * MS, RPC]


def order(gap):
    return classify([0, gap, RPC], CLOCK, RPC)


@pytest.mark.parametrize(
    ("gap", "state"),
    [
        (80 * MS, "fast"),
        (80 * MS + 1, "unknown"),
        (100 * MS, "unknown"),
        (120 * MS, "unknown"),
        (120 * MS + 1, "slow"),
    ],
)
def test_pre_payment_cutoff_is_strict_even_at_one_nanosecond(gap, state):
    assert LIMIT == 20 * MS
    assert order(gap) == {
        "state": state,
        "reasons": ["threshold"] if state == "unknown" else [],
        "shift_min": 0,
        "shift_max": 0,
        "gap_ns": gap,
    }


@pytest.mark.parametrize(
    ("before", "after", "delta", "expected"),
    [
        (0, 0, -LIMIT, "fast"),
        (0, 0, -LIMIT - 1, "unknown"),
        (0, 0, LIMIT, "fast"),
        (0, 0, LIMIT + 1, "unknown"),
        (7 * MS, 13 * MS, 0, "fast"),
        (7 * MS + 1, 13 * MS, 0, "unknown"),
        (15 * MS, 25 * MS, LIMIT, "fast"),
        (15 * MS, 25 * MS + 1, LIMIT, "unknown"),
    ],
)
def test_both_brackets_and_negative_relative_walls(before, after, delta, expected):
    w0 = -(10**17)
    w1 = w0 + RPC + delta
    clock = [before, w0, M1, M1 + RPC, w1, after]
    result = classify([w0, w0 + MS, w0 + 3 * MS], clock, RPC)
    assert result["shift_min"] == delta - before - after
    assert result["shift_max"] == delta
    assert result["state"] == expected
    assert result["reasons"] == (["clock_shift"] if expected == "unknown" else [])


@pytest.mark.parametrize(
    ("mark", "reasons"),
    [
        ([-1, MS, RPC], ["outside_wall"]),
        ([0, MS, RPC + 1], ["outside_wall"]),
        ([0, RPC + 1, RPC], ["marker_order", "outside_wall"]),
        ([0, -1, RPC], ["marker_order", "outside_wall"]),
        ([0, 0, RPC], ["marker_order"]),
        ([0, MS, MS], ["marker_order"]),
        ([0, MS, RPC + LIMIT], ["outside_wall"]),
        ([0, MS, RPC + LIMIT + 1], ["outside_wall", "rpc_envelope"]),
    ],
)
def test_all_three_logs_must_be_inside_closed_wall_range_and_in_order(mark, reasons):
    result = classify(mark, CLOCK, RPC)
    assert result["state"] == "unknown" and result["reasons"] == reasons


def test_inverted_wall_does_not_replace_the_negative_gap_with_rpc_time():
    elapsed = 188 * MS
    clock = [1, 0, M1, M1 + elapsed, -623 * MS, 2]
    result = classify([0, -626 * MS, -624 * MS], clock, elapsed)
    assert result["state"] == "unknown"
    assert result["gap_ns"] == -626 * MS
    assert result["shift_max"] == -811 * MS
    assert result["reasons"] == ["clock_shift", "marker_order", "outside_wall"]


def test_concurrent_reasons_preserved_without_clipping_or_sorting():
    result = classify(
        [-200 * MS, -100 * MS, RPC], [1, 0, M1, M1 + RPC, RPC - LIMIT, 0], RPC
    )
    assert result["reasons"] == [
        "clock_shift",
        "outside_wall",
        "rpc_envelope",
        "threshold",
    ]


@pytest.mark.parametrize(
    ("mark", "clock", "elapsed"),
    [
        (None, CLOCK, RPC),
        (MARK[:-1], CLOCK, RPC),
        ([0, True, RPC], CLOCK, RPC),
        ([0, 1.0, RPC], CLOCK, RPC),
        (MARK, CLOCK[1:], RPC),
        (MARK, [False, *CLOCK[1:]], RPC),
        (MARK, [-1, *CLOCK[1:]], RPC),
        (MARK, [M1 + 1, *CLOCK[1:]], RPC),
        (MARK, [*CLOCK[:-1], -1], RPC),
        (MARK, [0, 0, -1, RPC - 1, RPC, 0], RPC),
        (MARK, [0, 0, M1, M1, 0, 0], 0),
        (MARK, [0, 0, M1, M1 - 1, 0, 0], -1),
        (MARK, [0, 0, M1, M1 + 1, 1, 0], True),
        (MARK, CLOCK, RPC + 1),
        (MARK, CLOCK, float(RPC)),
    ],
)
def test_malformed_monotonic_or_structural_data_never_enter_the_bounds(
    mark, clock, elapsed
):
    with pytest.raises(ValueError):
        classify(mark, clock, elapsed)


@pytest.mark.parametrize(
    ("slow", "unknown", "business"),
    [
        (0, 2, "fast"),
        (2, 0, "fast"),
        (2, 1, "undetermined"),
        (0, 12, "undetermined"),
        (9, 0, "undetermined"),
        (9, 3, "undetermined"),
        (10, 2, "slow"),
        (12, 0, "slow"),
    ],
)
def test_twelve_orders_are_kept_under_both_extremes(slow, unknown, business):
    values = (
        [order(180 * MS)] * slow
        + [order(100 * MS)] * unknown
        + [order(10 * MS)] * (12 - slow - unknown)
    )
    original = deepcopy(values)
    assert bounds(values) == {
        "lower": slow,
        "upper": slow + unknown,
        "unknown": unknown,
        "business": business,
    }
    assert values == original


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        "slow",
        {"state": "slow"},
        {**order(MS), "state": "unknown"},
        {**order(100 * MS), "reasons": [False]},
        {**order(MS), "shift_max": -1},
    ],
)
def test_bad_classification_is_not_a_fast_order(bad):
    with pytest.raises(ValueError):
        bounds([order(MS)] * 11 + [bad])


@pytest.mark.parametrize("count", [0, 11, 13])
def test_denominator_cannot_change(count):
    with pytest.raises(ValueError):
        bounds([order(MS)] * count)
