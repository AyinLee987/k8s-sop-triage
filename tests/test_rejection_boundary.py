"""Cross-check conservative timing verdicts against all short nested intervals."""

from collections import defaultdict
from itertools import combinations_with_replacement, product

import pytest

from scripts import rejection_boundary as boundary

LIMIT = 180_000_000


def test_duration_can_explain_a_crossing_but_not_an_earlier_slow_stage():
    assert boundary.THRESHOLD_NS == LIMIT
    assert boundary.examine(LIMIT) == "unknown"
    assert boundary.examine(2 * LIMIT - 1, duration=LIMIT) == "during"
    assert boundary.examine(2 * LIMIT, duration=LIMIT) == "unknown"
    assert boundary.examine(2 * LIMIT, start=LIMIT) == "before"
    assert boundary.examine(LIMIT, start=LIMIT, duration=0) == "before"
    assert boundary.examine(LIMIT, start=LIMIT - 1, duration=0) == "after"
    assert boundary.examine(LIMIT, start=LIMIT - 1, duration=1) == "during"
    assert boundary.examine(LIMIT, start=LIMIT - 1) == "unknown"
    assert boundary.examine(LIMIT - 1) == "fast"


def test_independent_bounds_need_not_share_a_time_origin():
    assert boundary.reference(LIMIT, 0, LIMIT - 1, LIMIT) == "during"
    assert boundary.reference(LIMIT, 0, LIMIT, LIMIT - 1) == "unknown"
    assert boundary.reference(LIMIT, 0, LIMIT, LIMIT) == "unknown"
    assert boundary.reference(LIMIT, LIMIT, LIMIT, LIMIT) == "before"
    assert boundary.reference(LIMIT - 1, 0, 0, 0) == "fast"


def _exact(total, start, end):
    if total < 3:
        return "fast"
    if start >= 3:
        return "before"
    return "during" if end >= 3 else "after"


def test_all_partial_views_at_a_small_threshold(monkeypatch):
    monkeypatch.setattr(boundary, "THRESHOLD_NS", 3)
    by_view = defaultdict(set)
    for start, end, total in combinations_with_replacement(range(8), 3):
        for s, d in product([None, start], [None, end - start]):
            by_view[total, s, d].add(_exact(total, start, end))
    for (total, s, d), phases in by_view.items():
        expected = next(iter(phases)) if len(phases) == 1 else "unknown"
        assert boundary.examine(total, start=s, duration=d) == expected


def test_all_consistent_independent_bounds_at_a_small_threshold(monkeypatch):
    monkeypatch.setattr(boundary, "THRESHOLD_NS", 3)
    for outer in range(7):
        for low, high, end_low in product(range(outer + 1), repeat=3):
            if low > min(high, end_low):
                continue
            phases = {
                _exact(total, start, end)
                for start, end, total in combinations_with_replacement(
                    range(outer + 1), 3
                )
                if low <= start <= high and end >= end_low
            }
            expected = next(iter(phases)) if len(phases) == 1 else "unknown"
            assert boundary.reference(outer, low, high, end_low) == expected


@pytest.mark.parametrize("bad", [-1, True, False, 1.0, "0"])
def test_invalid_nanoseconds_even_for_fast_orders(bad):
    for i in range(4):
        bounds = [2, 0, 1, 1]
        bounds[i] = bad
        with pytest.raises(ValueError):
            boundary.reference(*bounds)
    for i in range(3):
        span = [2, 0, 1]
        span[i] = bad
        with pytest.raises(ValueError):
            boundary.examine(span[0], start=span[1], duration=span[2])


@pytest.mark.parametrize("start,duration", [(3, None), (None, 3), (2, 1)])
def test_bad_nesting_cannot_be_classified_as_fast(start, duration):
    with pytest.raises(ValueError):
        boundary.examine(2, start=start, duration=duration)


@pytest.mark.parametrize(
    "bounds", [(2, 1, 0, 2), (2, 1, 1, 0), (2, 0, 3, 1), (2, 0, 1, 3)]
)
def test_invalid_independent_bounds(bounds):
    with pytest.raises(ValueError):
        boundary.reference(*bounds)
