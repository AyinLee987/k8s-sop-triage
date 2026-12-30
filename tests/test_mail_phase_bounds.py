"""A single method timer cannot identify which unmeasured operation took the rest."""

import pytest

from scripts import mail_phase_bounds as b


def test_missing_timestamps_leave_only_clocked_facts():
    assert b.bounds(None, None, 93, 94, 20) == [[93, 93], [0, 94], [0, 94]]
    assert b.bounds(None, None, None, None, 0) == [[0, None]] * 3
    assert b.states(b.bounds(None, None, 93 * b.MS, 94 * b.MS, 20 * b.MS)) == "+??"
    with pytest.raises(ValueError):
        b.bounds(None, 2, 3, 4, 0)


@pytest.mark.parametrize(
    ("p", "t", "c", "m", "eps", "status"),
    [
        (190, 1, None, None, 20, "??-"),
        (190, 1, 187, None, 20, "+--"),
        (190, 1, None, 187, 20, "-+-"),
        (190, 186, None, 187, 20, "--+"),
        (190, 186, 1, None, 20, "--?"),
        (190, 93, 93, 94, 20, "+-+"),
        (190, 1, 93, 94, 20, "++-"),
        (190, 1, 93, 94, 50, "+??"),
        (190, 1, 180, 180, 20, None),
        (190, 260, None, None, 20, None),
        (50, 0, 50, 0, 0, "+--"),
    ],
)
def test_unattributed_gaps(p, t, c, m, eps, status):
    args = [x * b.MS if x is not None else None for x in (p, t, c, m, eps)]
    assert b.states(b.bounds(*args)) == status


def test_cannot_peek_at_unrequested_field():
    seen = []

    def read(k):
        seen.append(k)
        if k == "C":
            raise AssertionError("second read not justified")
        return 187 * b.MS

    result, order = b.consult("M_then_C", 190 * b.MS, b.MS, 20 * b.MS, read)
    assert order == "M" and seen == ["M"] and b.states(result) == "-+-"
    result, order = b.consult("logs", 190 * b.MS, b.MS, 20 * b.MS, read)
    assert order == "" and seen == ["M"] and b.states(result) == "??-"


def test_annotations_and_measured_lower_bounds_are_distinct():
    result = b.evaluate(
        [[0, 1], [100 * b.MS, 101 * b.MS], [0, None]],
        "C",
        [[99 * b.MS, 99 * b.MS], [0, b.MS], [0, b.MS]],
    )
    assert result["unknown"] == result["extra"] == result["missing"] == 1
    assert result["contradiction"] == result["excluded_slow"] == 1
    assert not result["exact"]


def test_archive():
    data = b.check()
    totals = data["20"]["totals"]
    assert (
        data["0"]["first"] == data["20"]["first"] == "M" and data["50"]["first"] is None
    )
    assert [totals[k]["reads"] for k in b.VIEWS] == [0, 72, 72, 144, 120, 108]
    assert [totals[k]["exact"] for k in b.VIEWS] == [11, 24, 36, 71, 71, 71]
    assert totals["M_then_C"]["differs_from_full"] == 0
    assert all(
        r["reversed_on_full"] == r["contradiction"] == 0 for r in totals.values()
    )
    assert data["50"]["totals"]["M_then_C"]["reads"] == 144
