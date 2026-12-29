import pytest

from scripts import history_holmes as hm
from scripts.holmes_pilot import FORMAT_V4


def fixture():
    p = "监控看到的用户侧情况：最近 120 秒" + FORMAT_V4
    return {
        "prompt": p,
        "result": "结果",
        "before": {"since": "1970-01-01T00:00:10Z", "seconds": 120},
    }, [
        {
            "role": "user",
            "content": p + "\nThe current UTC timestamp in seconds is 133.",
        },
        {"role": "tool", "content": "1970-01-01T00:00:10Z"},
    ]


def test_matching_log_is_not_a_reported_start():
    data, msgs = fixture()
    assert hm.timing(data, msgs) == {
        "offset": 3,
        "tool": True,
        "absolute": False,
        "shown": False,
        "answer": False,
    }


@pytest.mark.parametrize("fault", ["question", "clock", "duration"])
def test_changed_or_ambiguous_question(fault):
    data, msgs = fixture()
    if fault == "question":
        msgs[0]["content"] = "changed"
    if fault == "clock":
        msgs[0]["content"] += " The current UTC timestamp in seconds is 134."
    if fault == "duration":
        data["before"]["seconds"] = 100
    with pytest.raises(ValueError):
        hm.timing(data, msgs)


def test_nonfinal_is_retained_and_never_used_as_a_clean_result(monkeypatch):
    data, msgs = fixture()
    data.update(
        prompt_version="v4",
        result='结果\n```json\n{"root_causes":[]}\n```\n还有重要补充',
    )
    msgs.append({"role": "assistant", "content": data["result"]})
    monkeypatch.setattr(hm.io, "history", lambda _: msgs)
    monkeypatch.setattr(hm.io, "problem", lambda _: None)
    result = hm.inspect(data)
    assert result["state"] == "nonfinal" and not result["prose"]
    assert hm.summary({"FL02-r1": result})["n"] == 1
    msgs[-1]["content"] = "another report"
    with pytest.raises(ValueError):
        hm.inspect(data)
