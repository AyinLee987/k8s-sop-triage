from fractions import Fraction
from itertools import product

import pytest

from scripts import cart_overlap as t


@pytest.mark.parametrize(
    "end,start",
    [
        (None, None),
        (3, 3),
        (9, None),
        (8, 3),
        (7, 0),
        (None, 1),
        (18, 20),
        (4, 5),
        (9, -1),
    ],
)
def test_closed_form_matches_every_feasible_integer_time(end, start):
    c, s, tol = 8, 5, 2
    possibilities = []
    for elapsed, length, x in product(
        range(c - tol, c + tol + 1), range(s - tol, s + tol + 1), range(20)
    ):
        if end is not None and x + length > end:
            continue
        if start is not None and x > start:
            continue
        v = max(0, min(elapsed - x, length))
        possibilities.append((v, Fraction(v, elapsed)))
    measured = t.limits(c, s, end, start, tol)
    if not possibilities:
        assert measured == {"decision": "conflict"}
        return
    values, ratios = zip(*possibilities, strict=True)
    assert measured["ns"] == [min(values), max(values)]
    assert measured["ppm"] == [
        int(min(ratios) * t.MS),
        -int((-max(ratios) * t.MS) // 1),
    ]
    assert measured["decision"] == (
        "inner" if min(ratios) > 0.5 else "outer" if max(ratios) < 0.5 else "unknown"
    )


def test_half_is_unknown():
    assert t.limits(120, 60, 60, None, 0)["decision"] == "unknown"
    assert t.limits(120, 240, 300, None, 0)["decision"] == "unknown"
    assert t.limits(120, 240, 299, None, 0)["decision"] == "inner"
    assert t.limits(120, 240, 239, None, 0)["decision"] == "conflict"
    assert t.limits(120, 240, 239, None, 2)["decision"] == "inner"
    assert t.limits(120, 240, None, None, 0)["decision"] == "unknown"
    assert t.limits(120, 59, None, None, 0)["decision"] == "outer"


def test_nonpositive_durations_and_unknown_conditions_rejected():
    with pytest.raises(ValueError):
        t.limits(0, 2, tol=0)
    with pytest.raises(ValueError):
        t.interval({}, {}, "foo", 0)
    with pytest.raises(ValueError):
        t.replay([])
