from scripts import burst_order_result as r


def test_pre_injection_signal_earns_no_credit():
    events = {"x": {"choices": {"first": "a"}, "finish": [{"second": -3}]}}
    sent = {"s": {"case": "x", "last": {"service": "a"}}}
    for delay in [2, 3]:
        v = r.guard(
            events, {"x": {"delta": delay, "target": "a"}}, {"x": "b"}, sent, "first"
        )
        assert v["affected"] == ["s"]
        assert v["prevented"] == (["s"] if delay == 3 else [])
        assert v["before"] == (["x"] if delay < 3 else [])


def test_prevented_and_lost():
    x = r.verified()
    for g in x.values():
        assert all(
            not g["guards"][m]["flag"] for m in ("first", "last", "two", "start")
        )
    assert x["q"]["guards"]["emitter"]["prevented_cases"] == ["q058", "q082"]
    assert x["u"]["guards"]["emitter"]["lost_cases"] == ["u023", "u028"]
    assert x["q"]["aliases"] == 186 and x["q"]["fixed_unknown"] == 0
    assert not x["q"]["after_mapping"]["hit"]


def test_render():
    assert r.t.DOC.with_suffix(".html").read_text(encoding="utf8") == r.render()
