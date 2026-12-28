from itertools import product

import pytest

from scripts import window_count_claims as w


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("十条，五行，两条，一条", {1, 2, 5, 10}),
        ("20 分钟 10,236 行、0 条", {10236, 0}),
        ("1.5行、逾十五条、两百一十行、10,23 条", set()),
        ("只有 123 行，不是 200 次或 122ms", {123}),
        ("显示 **12** 条，另有 12 logs", {12}),
    ],
)
def test_expression(text, expected):
    assert w.numbers(text) == expected


def test_unknown_time_of_text_removed_rows():
    # The same observed counters can arise with any subset of the earlier
    # text rejects inside the time window. Check both endpoints are attainable.
    for drop, excluded, outside, available in product(range(4), repeat=4):
        total = drop + excluded + outside + available
        page = {
            "total": total,
            "matched": total - drop,
            "excluded": excluded,
            "available": available,
            "shown": min(available, 1),
        }
        lost, low, high = w.range_counts(page)
        possible = {
            available + sum(times) for times in product([0, 1], repeat=drop + excluded)
        }
        assert lost == outside
        assert possible == set(range(low, high + 1))


def test_empty_does_not_force_zero():
    page = {"total": 90, "matched": 2, "excluded": 0}
    assert w.range_counts(page) == (2, 0, 88)
    assert w.range_counts(page | {"matched": 90}) == (90, 0, 0)


def test_impossible_counts():
    with pytest.raises(ValueError):
        w.range_counts(
            {"total": 4, "matched": 2, "excluded": 1, "available": 2, "shown": 2}
        )
