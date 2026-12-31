"""Pre-window support and continuity on invented time series."""

from fractions import Fraction

from scripts import metric_streak as m


def channel(post, when=None):
    tick = list(range(-50, 0, 10)) + (
        list(range(0, len(post) * 10, 10)) if when is None else when
    )
    return tick, list(map(Fraction, [0, 1, 2, 3, 4] + post))


def test_three_points_require_same_side_and_bounded_gaps():
    for post, ticks, expected in [
        ([5, 7, 9], [0, 15, 30], [3, 0, 3]),
        ([5, 7, 9], [0, 16, 26], [2, 0, 2]),
        ([5, -3, 7], None, [3, 1, 1]),
        ([-3, -2, -1], None, [3, 3, 0]),
        ([5, 4, 5], None, [3, 0, 1]),
    ]:
        v = m.evaluate(*channel(post, ticks), 0)
        assert v["longest"] == expected


def test_unanswered_channel_stays_in_denominator_without_faking_a_value():
    d = m.page({"a": [channel([6] * 3), channel([])], "b": [channel([1] * 3)]}, 0)
    a = d["rows"]["a"]
    assert a["values"] == {
        "share": 0.5,
        "count": 1,
        "absent": 0.5,
        "union": 1.0,
        "up": 2.0,
        "absolute": 2.0,
    }
    assert a["missing"] == 1 and a["testable"] == 1 and not a["stable"]
    assert d["picks"]["share"] == "a"


def test_single_hit_removed_and_ties():
    ch = channel([8] * 3)
    d = m.page({"a": [ch, ch], "b": [ch, channel([1] * 3)]}, 0)
    assert d["rows"]["a"]["stable"]
    same = m.page({"b": [ch], "a": [ch]}, 0)
    assert same["picks"]["share"] is None
    assert same["ties"]["share"] == ["a", "b"]


def test_signed_offset_and_support_are_before_only():
    assert m.evaluate([1, 2, 3], [3, 4, 5], 2) is None
    v = m.evaluate(*channel([-20, -30]), 0)
    assert v["up"] == -11 and v["absolute"] == 16
    t, y = channel([10, 0])
    y[:5] = [Fraction(2)] * 5
    assert m.evaluate(t, y, 0)["up"] == 8
    assert m.evaluate(t, y, 0)["constant_scale"]


def test_duplicate_times_and_distinct_same_item_names():
    head = m.data.COLUMNS.split(",")

    def row(name, y):
        return ["i", name, "a", "1", str(y), "db"]

    out, stats = m.series(
        iter([head, row("x", 4), row("x", 4), row("x", 5), row("y", 1)])
    )
    assert stats == {"rows": 4, "duplicates": 1, "conflicts": 1}
    assert out["db"] == [([], []), ([1], [1])]


def test_control_windows_are_fixed_and_disjoint():
    base = m.control_cuts({})
    t = base["u03"]
    remaining = m.control_cuts({"i": t})
    assert len(base) == 18 and len(remaining) == 15
    assert set(base) - set(remaining) == {"u02", "u03", "u04"}
