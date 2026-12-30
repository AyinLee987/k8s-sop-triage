"""A missing link requires a comparator; a warning does not establish an impression."""

import pytest

from scripts import ad_page_impact as s


def row(ad, warning):
    return [1, 1, 200, True, ad, 2, warning]


def test_holdout_link_and_target_warning_are_independent():
    left = row(False, True)
    assert s.evaluate([[left, row(False, False)]], "A", "home")["observed"] == 0
    assert s.evaluate([[row(True, False), left]], "B", "product")["observed"] == 1
    assert (
        s.evaluate([[row(False, False), row(True, False)]], "A", "product")[
            "filtered_fn"
        ]
        == 1
    )
    assert s.evaluate([[left, row(False, False)]], "A", "product")["filtered_fp"] == 1
    left[2] = 503
    with pytest.raises(ValueError):
        s.evaluate([[left, row(True, False)]], "A", "product")


def test_changed_home_behavior_stops_the_transfer():
    d = s.check()
    d["controls"]["B"]["late"]["home"]["ad_control"] = 1
    assert not s.supported(d["controls"])


@pytest.mark.parametrize(
    "line",
    [
        "共 40 次广告警告",
        "最多 40 次广告缺失",
        "40 次用户页广告调用失败",
        "可能有 40 次广告缺失",
        "40 次请求，广告缺失",
        "140 次用户页广告缺失",
        "1,040 次用户页广告缺失",
    ],
)
def test_no_claim_or_qualified_claim(line):
    assert s.reminders(line, 40, 35)["focused"] == []


def test_origins_and_lines():
    t = "41 次用户页广告缺失\n40 次用户页广告缺失\n广告位缺失共 40 次\n广告位缺失 41 次"
    assert s.reminders(t, 40, 32) == {"broad": [2, 3], "focused": [2, 3]}
    assert not s.reminders(t, 40, 40)["focused"]


def test_html_calibration_and_report_counts_are_separate():
    x = s.check()
    assert all(v["late"]["home"]["unfiltered_fp"] == 83 for v in x["controls"].values())
    assert all(v["late"]["product"]["observed"] == 83 for v in x["controls"].values())
    reports = [
        r
        for d in x["scenes"].values()
        for r in d["reports"]
        if r["status"] == "verified"
    ]
    assert len(reports) == 7
    assert sum(len(r["broad"]) for r in reports) == 15
    assert [(r["first_log"], r["focused"]) for r in reports if r["focused"]] == [
        (8, [108])
    ]
