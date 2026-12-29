import pytest

from scripts import history_payment_trial as t


def test_blind_inputs():
    a = t.prepare()
    assert (
        a.seal()["sign"]
        == "7b7b3a84514f84f3a34cda041e005c21dc270b566efeea463c2d68d4f4ed3c58"
    )
    assert len(a.jobs) == 36 and len(set(a.prompts.values())) == 18
    assert a.seal()["model"] == "gpt-6.3-astra"
    assert t.appendix("N") == {}
    u, p = t.appendix("U"), t.appendix("P")
    assert u["版本参考"] == p["版本参考"]
    assert u["条目"] == sorted(p["条目"]) != p["条目"]
    assert p["条目"][3:6] == ["GetQuote", "Convert（运费）", "Charge"]
    for k in ("支付", "运费", "换汇", "35", "网络", "报价", "RPC"):
        assert k not in t.NOTE


def test_invalid_quote_retains_action():
    p = {"list": [{}], "body": "0123456789" * 2}
    prob = {"quote": "0123456789", "why": "test"}
    row = {"index": 1, "action": "keep", "problems": [prob]}
    result = {"items": [row]}
    assert t.inspect(p, result) == [["keep", [[None, t.h.digest(prob)]]]]
    prob["quote"] = "01234567890"
    assert t.inspect(p, result)[0][1][0][0] == [0, 11]
    for index in (True, 0, 2):
        with pytest.raises(ValueError):
            t.inspect(p, {"items": [{**row, "index": index}]})
    with pytest.raises(ValueError):
        t.inspect(p, {"items": []})
