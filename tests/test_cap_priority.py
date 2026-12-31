"""R355. Synthetic timing bounds and the frozen four-pair audit contract."""

from fractions import Fraction

import pytest

from scripts import cap_priority as priority


def test_bounds_use_midpoints_and_both_possible_elapsed_extremes():
    first = {"start": 10, "stop": 13}
    last = {"start": 10010, "stop": 10016}
    result = priority.bounds(first, last, 3, 1)
    assert isinstance(result, tuple)
    lower, center, upper = result
    assert all(isinstance(v, Fraction) for v in result)
    assert 0 < lower < center < upper
    assert lower * 10006 == center * Fraction(20003, 2) == upper * 9997
    assert priority.bounds(first, last, 6, 1) == tuple(2 * x for x in result)
    assert priority.bounds(first, last, 0, 1) == (0, 0, 0)


@pytest.mark.parametrize(
    ("first", "last", "throttled", "period_us"),
    [
        ((10, 20), (20, 40), 1, 100),
        ((10, 20), (19, 40), 1, 100),
        ((10, 20), (1, 5), 1, 100),
        ((10, 20), (30, 40), -1, 100),
        ((10, 20), (30, 40), 1, 0),
        ((10, 20), (30, 40), 1, -1),
    ],
)
def test_invalid_bounds(first, last, throttled, period_us):
    with pytest.raises(ValueError):
        priority.bounds(
            {"start": first[0], "stop": first[1]},
            {"start": last[0], "stop": last[1]},
            throttled,
            period_us,
        )


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([4, 1, 3, 8], [1, 4]),
        ([1, 4, 1, 4], [2, 4]),
        ([2, 4, 1, 2], []),
        ([0, 0, 0, 0], []),
    ],
)
def test_top_two_only_rejects_ties_at_the_cutoff(values, expected):
    assert priority.top_two(values) == expected


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        ((1, 2, 4), True),
        ((1, 2, 5), False),
        ((1, 2, 6), False),
        ((1, 7, 8), False),
    ],
)
def test_separation_requires_strict_gap_from_every_other_interval(other, expected):
    ranges = [(8, 9, 10), other, (5, 7, 9), (1, 3, 4)]
    intervals = [tuple(map(Fraction, bounds)) for bounds in ranges]
    assert priority.separated(intervals) is expected


def test_four_pair_audit_contract():
    result = priority.audit()
    assert isinstance(result, dict)
    assert isinstance(result["pairs"], list) and len(result["pairs"]) == 4
    assert isinstance(result["selected"], dict)
    assert result["selected"]["quota"] == []
    assert result["selected"]["throttled"] == []
    assert result["selected"]["later"] == [3, 4]
    assert result["target"] == [3, 4]
    assert [p["order"] for p in result["pairs"]] == ["AB", "BA", "BA", "AB"]
    assert [p["low_stage"] for p in result["pairs"]] == [1, 4, 6, 7]


def test_published_priority_result():
    assert priority.audit() == priority.h.get(
        priority.source.FILE.with_name("CAP_PRIORITY.json")
    )


def test_cpu_units_and_time_normalization():
    raw = priority.h.get(priority.source.FILE)
    stage = priority.source.replay(raw)["windows"][0]
    signals, band = priority.low_signals(stage, raw[0])
    assert signals["quota"] == 30
    assert signals["elapsed"] == band[1]
    assert signals["recorded"] == Fraction(108, 623)
    assert signals["mean_cpu_to_limit"] / signals["elapsed"] == Fraction(
        781555, 108 * 3000
    )
    assert signals["post_p95_ms"] == Fraction(17282934, 1000000)
