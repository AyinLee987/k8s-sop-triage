"""Compare exact extrema against exhaustive assignments of tiny duration histograms."""

from collections import defaultdict
from itertools import combinations_with_replacement

import pytest

from scripts import catalog_histogram as replay
from triage.histogram_counts import at_least


@pytest.mark.parametrize("threshold", range(1, 7))
@pytest.mark.parametrize("edges", [(), (0,), (1, 3), (3, 6), (0, 1, 2, 3, 4, 5, 6)])
def test_exhaustive_small_increments(threshold, edges):
    for n in range(4):
        possible = defaultdict(list)
        for values in combinations_with_replacement(range(12), n):
            if sum(values) > 11:
                continue
            counts = tuple(sum(x <= edge for x in values) for edge in edges)
            possible[counts].append((sum(values), sum(x >= threshold for x in values)))
        for counts, feasible in possible.items():
            seen = dict(zip(edges, counts, strict=True))
            for lo in range(12):
                for hi in {lo, min(lo + 2, 11)}:
                    answers = [k for s, k in feasible if lo <= s <= hi]
                    if not answers:
                        with pytest.raises(ValueError):
                            at_least(n, seen, threshold, sum_range=(lo, hi))
                    else:
                        assert at_least(n, seen, threshold, sum_range=(lo, hi)) == (
                            min(answers),
                            max(answers),
                        )


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_one_nanosecond_either_side(offset):
    t = replay.THRESHOLD
    slow = int(offset >= 0)
    assert replay.project([t + offset], replay.CURRENT, 0) == (slow, slow)
    assert replay.project([t + offset], replay.EXTRA, None) == (int(offset > 0), 1)
    assert at_least(1, {t - 1: int(offset < 0)}, t) == (slow, slow)


def test_known_slow_and_unknown_in_unbounded_last_bucket():
    assert at_least(4, {2: 1, 8: 3}, 7) == (1, 3)
    assert at_least(4, {2: 1, 8: 3}, 7, sum_range=(15, 15)) == (1, 1)
    assert at_least(4, {2: 1, 8: 3}, 7, sum_range=(1000, 1000)) == (1, 3)
    assert at_least(3, {}, 9, sum_range=(1000, 1000)) == (1, 3)
    assert at_least(0, {1: 0}, 9, sum_range=(0, 0)) == (0, 0)


@pytest.mark.parametrize(
    "total,buckets,threshold,limits",
    [
        (True, {}, 1, None),
        (1, {True: 0}, 1, None),
        (1, {2: 1.0}, 1, None),
        (4, {1: 3, 2: 1}, 2, None),
        (4, {2: 5}, 2, None),
        (4, {-1: 1}, 2, None),
        (4, {2: 1}, 0, None),
        (4, {2: 0}, 1, (0, 11)),
        (3, {1: 3}, 3, (4, 4)),
        (0, {}, 3, (1, 4)),
        (5, {}, 1, (9, 8)),
        (2, {}, True, (0, 1)),
        (2, {}, 3, (1, False)),
        (1, {}, 1, (2,)),
        (2, {}, 1, (-1, 0)),
    ],
)
def test_inconsistent(total, buckets, threshold, limits):
    with pytest.raises(ValueError):
        at_least(total, buckets, threshold, sum_range=limits)


def test_coverage_does_not_imply_majority():
    result = replay.run()
    sep = result["separate"]
    assert sep["current"]["score"]["width"] == 66
    assert sep["default"]["score"] == sep["current"]["score"]
    for tol in (0, 1, 10):
        score = sep["current+sum" + str(tol)]["score"]
        assert score["any_yes"] == 9 and score["any_no"] == 15
        assert score["most_yes"] == 0 and score["most_no"] == 15
        assert score["width"] == 27
        mixed = result["pooled"]
        assert mixed["current+sum" + str(tol)]["score"]["width"] == 58
        assert mixed["five+sum" + str(tol)]["score"]["width"] == 43
        assert mixed["default+sum" + str(tol)] == mixed["five+sum" + str(tol)]
    assert sep["extra"]["score"]["exact"] == 22
    assert result["pooled"]["extra"]["score"]["most_yes"] == 1
