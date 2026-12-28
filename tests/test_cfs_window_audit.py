from datetime import timedelta

import pytest

from scripts import cfs_window_audit as a

T0 = a.stamp("2026-01-01T00:00:00Z")
ROW = "| app-123-a | 2 | 4 | 5 | 10%（1/10） | 10% | 20 | 3 | 4 | 0 |"
HEADER = "| Pod | elapsed |\n|---|---|\n"
END = "第 1 行  2026-01-01T00:00:00.000Z 至 2026-01-01T00:00:10.000Z"
SAMPLE = {
    "revision": 2,
    "cpu_m": 2,
    "issues": [],
    "throttled": "0/10",
    "throttled_share": 0,
    "coverage": {"replicas": 1, "cpu": 1, "cfs": 1},
}


def test_intersection_is_not_wall_or_window():
    def measured(l, r):
        return a.overlap((T0 + timedelta(seconds=l), T0 + timedelta(seconds=r)), T0, 10)

    assert measured(6, 14)[:3] == (8, 4, 40)
    assert measured(-2, 3)[:3] == (5, 3, 30)
    assert measured(12, 13)[:3] == (1, 0, 0)
    assert measured(-1, 11) == (12, 10, 100, 100, 100)
    assert measured(5, 10)[-1] == 50
    assert a.overlap(None, T0, 10) == (None,) * 5


def test_endpoints_relate_only_to_named_rows():
    rows = a.parse_pods(HEADER + ROW + "\n" + ROW.replace("123", "124") + "\n" + END)
    assert rows == [
        ("app", (1, 10), (T0, T0 + timedelta(seconds=10))),
        ("app", (1, 10), None),
    ]
    assert (
        a.parse_pods(HEADER + ROW + "\n第 1 行  " + a._UNMATCHED)[0][2] == a._UNMATCHED
    )
    assert a.parse_pods(HEADER + ROW.replace("10%（1/10）", "-")) == [
        ("app", None, None)
    ]


@pytest.mark.parametrize(
    "suffix",
    [END + "\n" + END, END.replace("第 1", "第 2"), END.replace("10.000", "00.000")],
)
def test_inconsistent_ranges_stop(suffix):
    with pytest.raises(ValueError):
        a.parse_pods(HEADER + ROW + "\n" + suffix)


def test_periods_are_not_counts_of_requests():
    assert a.container(SAMPLE) == (0, 10)
    assert a.container(
        {
            **SAMPLE,
            "throttled": "0/0",
            "throttled_share": None,
            "issues": ["no_periods"],
        }
    ) == (0, 0)
    for wrong in (
        {"throttled": "0/0"},
        {"throttled": "11/10"},
        {"throttled_share": 0.5},
        {"utc": 1},
    ):
        with pytest.raises(ValueError):
            a.container({**SAMPLE, **wrong})
