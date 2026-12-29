import pytest

from scripts import history_handoff_trial as t


def test_factorial():
    stage = t.prepare()
    assert stage.seal() == {
        "sign": "f48cd1adf1d73fd1814d9680db9eb1cad128be1cf2330e92d79a8f1c97408665",
        "shape": "7ea9ca2dac8952ea5a142d52d5bda6f0cf67adb99ee352af48c604e9d337f094",
        "model": "gpt-6.3-astra",
        "effort": "high",
    }
    assert len(stage.jobs) == 48 and len(set(stage.prompts.values())) == 24
    assert len({tuple(v) for v in stage.jobs.values()}) == 48
    for i in range(1, 49, 4):
        keys = [f"{j:03}" for j in range(i, i + 4)]
        assert len({(stage.jobs[k][0], stage.jobs[k][2]) for k in keys}) == 1
        assert {stage.jobs[k][1] for k in keys} == set(t.ARMS)
        assert (
            len({stage.prompts[k].removeprefix(t.note(stage.jobs[k][1])) for k in keys})
            == 1
        )
    assert t.note("B").replace(t.SCOPE + "\n", "") == t.note("D")
    assert t.note("B").replace(t.DECISION + "\n", "") == t.note("S")
    assert t.note("S").replace(t.SCOPE + "\n", "") == t.note("A")


def test_actions_survive_a_failed_citation():
    item = {
        "index": 1,
        "evidence": "gap",
        "action": "keep",
        "quote": "12345678",
        "why": "abc",
    }
    p = {"list": [{}], "body": "12345678" * 2}

    def read(**fields):
        return t.inspect(p, {"items": [{**item, **fields}]})[0]

    assert read()[:3] == ["gap", "keep", None]
    assert read(quote="123456781")[2] == [0, 9]
    for bad in ({"index": True}, {"evidence": "keep"}, {"action": "gap"}, {"why": " "}):
        with pytest.raises(ValueError):
            read(**bad)
