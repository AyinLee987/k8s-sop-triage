import pytest

from scripts import commitment_evidence as e

NAMES = ["aa", "bb", "aa-v2", "cache"]


def test_language_and_offsets():
    text = "耗时升高。仍缺数据库计时，无法可靠区分链路与数据库执行。"
    out = e.flags(text, NAMES)
    loc = out["phrases"][0]
    assert out["word"] and out["D"] and out["L"]
    assert loc["roles"] == ["link", "store"]
    assert text[slice(*loc["gap"])] == "无法可靠区分"
    assert text[slice(*loc["range"])].startswith("仍缺")
    assert not e.flags("客户端无法；区分网络和服务端", NAMES)["D"]
    assert not e.flags("不能，区分客户端和服务端", NAMES)["L"]
    assert e.flags("不能" + "甲" * 8 + "区分", NAMES)["D"]
    assert not e.flags("不能" + "甲" * 9 + "区分", NAMES)["D"]


def test_distinct_endpoints():
    assert e.flags("尚不能判定是 aa 或 aa-v2", NAMES)["L"]
    assert not e.flags("尚不能判定是 aa 或 aa-v3", NAMES)["L"]
    assert not e.flags("无法确定 aa，aa。bb", NAMES)["L"]
    assert not e.flags("无法判断调用方和客户端", NAMES)["L"]
    assert not e.flags("未能确定网络。联系下游", NAMES)["L"]
    assert e.flags("缺错误码", NAMES)["word"]
    assert not e.flags("缺错误码", NAMES)["D"]
    with pytest.raises(ValueError):
        e.flags("", NAMES)
