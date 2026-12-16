"""Container-time buckets apply only to verified, empty time selections."""

import json

import pytest

from triage import log_neighbors as neighbors

L = 2_000_000
R = L + 1000


def summary(*offsets):
    return neighbors.summarize(
        [L + d if d < 0 else R + d for d in offsets], left_ms=L, right_ms=R, expected=len(offsets)
    )


def test_edges_are_closed_away_from_the_window_no_timestamps_escape():
    view = summary(-1, -1, -100, -101, -1001, -5000, -5001, -30001, 1, 1000, 5001, 30000, 30001)
    assert view == {"before": [3, 1, 2, 1, 1], "after": [1, 1, 0, 2, 1]}
    assert neighbors.eligible(view, before_ms=0, after_ms=0) == [0, 0]
    assert neighbors.eligible(view, before_ms=99, after_ms=1000) == [2, 5]
    assert neighbors.eligible(view, before_ms=100, after_ms=1001) == [5, 5]
    assert neighbors.eligible(view, before_ms=30000, after_ms=30000) == [11, 11]
    assert neighbors.eligible(view, before_ms=30001, after_ms=999999) == [11, 13]
    assert neighbors.nearest(view) == {"before": [1, 100], "after": [1, 100]}
    assert str(L) not in json.dumps(view)
    assert neighbors.suggest(view, limit=None, quantum_ms=1) is None


@pytest.mark.parametrize("time", [True, None, "123", L, L + 5, R, R - 1, 0, -1, 1.0])
def test_a_single_missing_or_inside_row_makes_the_input_inconsistent(time):
    with pytest.raises(ValueError):
        neighbors.summarize([L - 1, time], left_ms=L, right_ms=R, expected=2)


@pytest.mark.parametrize(
    "bad",
    [
        {"expected": 2},
        {"expected": True},
        {"expected": 0},
        {"stamps": []},
        {"stamps": {}},
        {"left_ms": True},
        {"left_ms": 0},
        {"right_ms": L - 1},
        {"right_ms": 0.5},
        {"right_ms": None},
    ],
)
def test_reject_clipped_or_malformed_evidence(bad):
    with pytest.raises(ValueError):
        neighbors.summarize(**{"stamps": [L - 5], "left_ms": L, "right_ms": R, "expected": 1, **bad})


def test_point_window_is_supported_but_is_not_the_requested_fractional_window():
    view = neighbors.summarize([L + 620, L + 920], left_ms=L, right_ms=L, expected=2)
    assert neighbors.nearest(view) == {"after": [101, 1000]}
    assert neighbors.suggest(view, limit=1, quantum_ms=1) is None


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"before": []},
        {"before": [0] * 5, "after": [0] * 5},
        {"before": [0] * 6, "after": [1] * 5},
        {"before": [0] * 5, "after": [False] * 5},
        {"before": [0] * 5, "after": [1, -1, 0, 0, 0]},
        {"before": [0] * 5, "after": [1] * 5, "unknown": True},
    ],
)
def test_decline_untrusted_counts(bad):
    with pytest.raises(ValueError):
        neighbors.eligible(bad, before_ms=100, after_ms=100)
    with pytest.raises(ValueError):
        neighbors.suggest(bad, limit=1, quantum_ms=1)


@pytest.mark.parametrize("bad", [True, False, None, 0.1, -1, "1000"])
def test_steps_are_nonnegative_integer_milliseconds(bad):
    with pytest.raises(ValueError):
        neighbors.eligible(summary(-50), before_ms=bad, after_ms=0)
    with pytest.raises(ValueError):
        neighbors.eligible(summary(-50), before_ms=0, after_ms=bad)


@pytest.mark.parametrize(
    "limit,unit", [(0, 1), (False, 1), ("1", 1), (-1, 1), (1, True), (1, 0), (1, 1500), (1, 1000.0)]
)
def test_invalid_limits_and_precision_modes(limit, unit):
    with pytest.raises(ValueError):
        neighbors.suggest(summary(20), limit=limit, quantum_ms=unit)


def test_nearest_side_vs_latest_row_after_limit():
    left = summary(-50, -90, 750)
    right = summary(-750, 50, 90)
    assert neighbors.suggest(left, limit=1, quantum_ms=1000) == {"before_ms": 1000, "after_ms": 0}
    assert neighbors.suggest(right, limit=1, quantum_ms=1000) is None
    assert neighbors.suggest(right, limit=1, quantum_ms=1) is None
    assert neighbors.suggest(right, limit=2, quantum_ms=1) == {"before_ms": 0, "after_ms": 100}
    assert neighbors.suggest(right, limit=None, quantum_ms=1000) == {"before_ms": 0, "after_ms": 1000}


def test_precision_is_a_real_constraint():
    right = summary(-800, 50, 800)
    assert neighbors.suggest(right, limit=1, quantum_ms=1000) is None
    assert neighbors.suggest(right, limit=1, quantum_ms=1) == {"before_ms": 0, "after_ms": 100}
    assert neighbors.suggest(summary(-30000, 40000), limit=1, quantum_ms=1000) == {
        "before_ms": 30000,
        "after_ms": 0,
    }
    overflow = summary(-30001)
    assert neighbors.nearest(overflow) == {"before": [30001, None]}
    assert neighbors.suggest(overflow, limit=None, quantum_ms=1) is None
