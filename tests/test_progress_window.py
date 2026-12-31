import json

import pytest

from scripts import progress_window as study


def read(n, at, *, success=True):
    event = {"at": at, "duration": 0.1, "n": n}
    if success:
        event["digest"] = "received"
    return event


def test_issued_after_not_just_spare_budget():
    old = read(1, 1.2)
    assert study.window([old], 1.5)["phase"] == "last"
    assert study.window([old], 1.5)["remaining"] == 31
    assert study.window([old], 1.3)["phase"] == "initial"
    point = study.window([old, read(2, 10, success=False)], 5)
    assert point["strict"] and point["five"] and not point["after_success"]
    assert point["returned"] == [1] and point["after"] == [2]


def test_no_inflight_or_near_boundary_allowed():
    calls = [read(1, 1), read(2, 2), read(3, 8)]
    point = study.window(calls, 2.04)
    assert point["phase"] == "middle" and not point["strict"]
    assert not study.window(calls, 7.01)["strict"]
    assert study.window(calls, 7)["strict"]
    assert study.window(calls, 2.105)["returned"] == [1]
    assert not study.window(calls, 2.105)["strict"]


def test_prompt_has_no_future_answer_or_site_name():
    stage = study.stage({"H01": ["开头", "分析", "后文"]})
    assert len(stage.jobs) == 6
    for j, (site, i, _) in stage.jobs.items():
        has = stage.prompts[j]
        assert site not in has
        packet = json.loads(has.removeprefix(study.REQUEST))
        assert packet["上一条"] == ["", "开头", "分析"][i - 1]
        assert packet["当前条"] == ["开头", "分析", "后文"][i - 1]
        if i < 3:
            assert "后文" not in has


def test_quote_must_be_literal_unique_and_current():
    value = {
        "items": [
            {
                "service": "cartservice",
                "mechanism": "cpu",
                "stance": "possible",
                "quote": "购物车",
            }
        ]
    }
    assert study.decode("查购物车", value)[0][-2:] == [1, 4]
    for item in ("购物车，购物车", "推荐服务"):
        with pytest.raises(ValueError):
            study.decode(item, value)


def test_literal_baseline_not_a_causal_classifier():
    assert study.baseline("提到购物车。排除推荐") == {
        "cartservice": False,
        "recommendationservice": True,
    }
    assert study.baseline("不能排除邮件") == {"emailservice": True}


def test_locked_timing():
    data = study.verified()
    points = [n for k in data["timeline"].values() for n in k["notes"]]
    assert len(points) == 17 and len(data["order"]) == 34
    assert len([n for n in points if n["strict"]]) == 4
    assert all(n["five"] == n["strict"] for n in points)
    assert sum(bool(n["after_success"]) and n["strict"] for n in points) == 1
