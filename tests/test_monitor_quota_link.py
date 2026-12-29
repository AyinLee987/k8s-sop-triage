"""Check the unit conversion, statement distance, and the limits of local extraction."""

from copy import deepcopy

import monitor_quota_audit as audit
import pytest

from scripts import monitor_quota_link as score


@pytest.mark.parametrize(
    "m,period,budget",
    [
        (9, 100, 1),
        (10, 100, 1),
        (11, 100, 1.1),
        (250, 100, 25),
        (25, 100, 2.5),
        (25, 200, 5),
        (30, 100, 3),
        (200, 100, 20),
    ],
)
def test_nominal_limit(m, period, budget):
    assert not score.mismatch(m, period, budget)
    assert score.mismatch(m, period, budget * 10)


@pytest.mark.parametrize(
    "m,period", [(True, 100), (0, 100), (25, 0), (25.5, 100), (25, False), (20, 1001)]
)
def test_not_a_stated_positive_limit(m, period):
    with pytest.raises(ValueError):
        score.nominal_us(m, period)


def test_distance_is_not_the_same_as_parsing():
    lines = [
        "CPU limit 40m",
        "",
        "每 100 ms 配额 4 ms",
        "4ms/周期",
        "配额 40m，每100ms有4ms",
    ]
    assert score.scope(lines, 1, 3, 100) == "adjacent"
    assert score.scope(lines, 1, 4, 100) == "inherited"
    assert score.scope(lines, 5, 5, 100) == "line"
    assert score.scope(lines, 1, 5, 100) == "inherited"
    assert score.scope(lines, 4, 4, 100) == "inherited"


def test_reading_must_point_to_both_units():
    lines = ["frontend CPU limit 125m", "每 100ms 只有 12.5ms 配额"]
    item = {
        "service": "frontend",
        "m": 125,
        "period": 100,
        "ms": 12.5,
        "limit_line": 1,
        "line": 2,
        "limit_quote": lines[0],
        "quote": lines[1],
        "retained": True,
    }
    assert audit.confirm(item, lines)[-1] == "adjacent"
    for wrong in (
        {"m": 25},
        {"ms": 2.5},
        {"limit_line": 2},
        {"line": 1},
        {"quote": "12."},
    ):
        with pytest.raises(ValueError):
            audit.confirm({**item, **wrong}, lines)


def test_freeze_and_repeated_formulas_are_not_new_papers():
    data = score.h.get(score.DOC)
    assert score.h.digest(data) == score.DIGEST
    summary = score.check(data)
    assert summary["counts"] == {
        "papers": 18,
        "stated": 12,
        "formulas": 33,
        "wrong": 4,
        "extracted": 0,
        "flagged": 0,
        "outside": 0,
        "retained": 4,
    }
    assert summary["distinct"] == 15
    assert summary["distance"] == {"line": 27, "adjacent": 3, "inherited": 3}
    assert summary["errors"] == {"FL01-r3": [45, 70, 73], "FV02-r3": [84]}
    for name, lines in summary["errors"].items():
        assert (
            next(x[-1] for x in data["pilot"][name]["readings"] if x[5] == lines[0])
            == "adjacent"
        )
    assert data["old_error"] == "FL04-r1" and data["old_line"] == 72
    assert data["counters"]["FV02-r3"]["rows"] == [[4, 60, 221], [33, 90, 404]]
    extra = deepcopy(data)
    extra["pilot"]["FL01-r3"]["readings"].append(
        extra["pilot"]["FL01-r3"]["readings"][0]
    )
    with pytest.raises(ValueError):
        score.check(extra)
