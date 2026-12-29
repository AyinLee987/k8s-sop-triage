import json

import pytest

from scripts import probe_turn_trial as t


def draft():
    lane = {"lead": "支付", "network": False, "why": "example"}
    return {"slow": [-1] * 6, "alpha": lane, "beta": lane.copy()}


def test_sealed():
    s = t.prepare()
    assert s.seal() == {
        "sign": "651ccc2df281b26db16a199494cb7a3ea42b4698291ff7e0c898dbcba9e8593d",
        "shape": "aa53d096a41a35e68687f3c5c9a2734c9189ad05e595b5a0301ed387d169a6ab",
        "model": "gpt-6.2-sol",
        "effort": "high",
    }
    assert len(s.jobs) == 12
    assert set(t.design()) == set(range(2, 14)) and {
        v[0] for v in t.design().values()
    } == {"AB", "BA"}
    for msg in s.prompts.values():
        for key in (
            "target",
            "stage",
            "delay",
            "queue",
            "total",
            "clock",
            "附页",
            "旧稿",
        ):
            assert key not in msg


def test_only_same_window_counters_appended():
    inputs = t.snap.archive()
    data = {i: draft() for i in t.design()}
    trial = t.prepare(data)
    assert len(trial.prompts) == 36
    for k, (i, arm, _) in trial.jobs.items():
        msg = trial.prompts[k]
        obs = inputs[i - 2]
        assert t.prompt(i, obs).removesuffix(t.OUTPUT) in msg
        if arm == "N":
            assert "附页" not in msg
            assert t.prompt(i, (*obs[:2], {}), arm, draft()) == msg
        else:
            arr = msg.split("] ")[-1].splitlines()[0]
            page = json.loads(arr)
            _, order, names = t.aliases(i)
            for key, (service, n, le) in zip(order, page, strict=True):
                assert service == names[key]
                assert [n, le] == (
                    obs[2][key]
                    if arm == "R"
                    else [
                        a - b
                        for a, b in zip(obs[1][key][-2:], obs[2][key], strict=True)
                    ]
                )


def test_reject_invalid_record():
    for bad in ([True] * 6, [-2] * 6, [-1] * 5):
        with pytest.raises(ValueError):
            t.validate({**draft(), "slow": bad}, False)
    with pytest.raises(ValueError):
        t.validate(draft(), True)
    assert t.validate({**draft(), "first": "甲"}, True)["first"] == "甲"
