import pytest
from test_ads_replay import records

from scripts import ads_replay as study
from scripts import ads_switch as switch


def labels():
    quiet = [["none", study.SPAN]]
    codes = [["none", 123], ["DeadlineExceeded", 20], ["Unavailable", study.SPAN - 143]]
    return [{"A": codes, "B": quiet}, {"A": quiet, "B": codes}]


def test_reversed_direction_and_sequential_totals():
    runs = records()
    for i, r in enumerate(runs):
        for pair in r["pairs"][123:143]:
            pair[i][5] = 110
    for i, result in enumerate(switch.summarize(runs, labels())):
        assert result["first25"]["target"]["ge110"] == 20
        assert result["first25"]["control"]["ge110"] == 0
        assert result["first25"]["frontend_paired_ms"] == 100
        assert result["AB"[i]][1] == {
            "first": 124,
            "count": 20,
            "code": "DeadlineExceeded",
            "target_minus_control_ms": 100,
        }
        assert result["AB"[1 - i]][0]["count"] == study.SPAN
    assert switch.compact(["none", "none", "other", "none"]) == [
        ["none", 2],
        ["other", 1],
        ["none", 1],
    ]


@pytest.mark.parametrize(
    "bad",
    [
        [["none", 123], ["Unavailable", study.SPAN - 124]],
        [["none", 123], ["Unavailable", study.SPAN - 122]],
        [["none", 124], ["other", study.SPAN - 124]],
        [["none", 123], ["DeadlineExceeded", True], ["other", study.SPAN - 124]],
        [["none", 123], ["unverified", study.SPAN - 123]],
        [["none", 100], ["none", 23], ["Unavailable", study.SPAN - 123]],
    ],
)
def test_run_lengths_must_cover_warning_positions_without_new_text(bad):
    with pytest.raises(ValueError):
        switch.segments(records()[0], bad, "A")
