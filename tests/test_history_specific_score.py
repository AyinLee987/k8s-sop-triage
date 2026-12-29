import pytest

from scripts import history_specific_score as score


def row(alerts):
    return {"issue": "", "usage": [2, 1, 0], "alerts": alerts}


def test_right_row_alone_is_not_detection_or_first_hit():
    data = {}
    for k, (s, arm, r) in score.task.design().items():
        reason = "other_reason" if arm == "open" else "time"
        alerts = []
        if s == "02":
            alerts = [["list", 3, [0, 0, 10], "cart_error", reason]]
            if r == 1:
                alerts.insert(0, ["list", 2, [0, 0, 10], "other", "separate"])
        if s == "22":
            alerts = [["list", 2, [2, 0, 8], "cpu", "contradicted"]]
        data[k] = row(alerts)
    result = score.summarize(data)
    assert result["open"]["stable"] == []
    assert result["rule"]["stable"] == ["02"]
    assert result["specific"]["sites"] == ["FL07"]
    a, b = result["rule"]["runs"]
    assert a["first"] == b["first"] == b["top"] == ["02"]
    assert a["top"] == []
    assert a["most"] == 2
    assert a["warned"] == 2
    assert a["cost"] == [72, 36, 0]
    assert a["counts"]["cpu"] == 1
    assert a["reasons"] == {"time": 1, "contradicted": 1, "separate": 1}


@pytest.mark.parametrize(
    "code,reason",
    [("payment", "time"), ("other", "other_reason"), ("cart_error", "bad")],
)
def test_no_invented_time_claim(code, reason):
    with pytest.raises(ValueError):
        score.mapped("02", ["list", 3, [0, 0, 10], code, reason])


def test_cannot_skip_empty_drafts():
    with pytest.raises(ValueError):
        score.summarize({})
