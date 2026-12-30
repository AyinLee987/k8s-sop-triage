import json
from collections import Counter

import pytest

from scripts import checkout_handoff as a


def test_frozen_balanced_and_no_hidden_fields():
    assert a.freeze() == a.LOCK
    people = a.cohort()
    old = a.b.check()["20"]["rows"]
    for i, v in people.items():
        assert set(v) == {"stage", "P", "T", "C", "M"}
        for view in a.CHOICES:
            bounds, used = a.b.consult(view, v["P"], v["T"], 20 * a.b.MS, v.__getitem__)
            assert old[i][view] == [a.b.states(bounds), used]
    for batch in (1, 2, 3):
        stage = a.initial(batch)
        assert Counter(x[1] for x in stage.jobs.values()) == {"CM": 12, "MC": 12}
        for prompt in stage.prompts.values():
            assert set(json.loads(prompt.splitlines()[-2])) == {"P", "T", "清单"}


def test_switch_does_not_edit_the_handoff():
    v = {"P": 1, "T": 2, "C": 123456789, "M": 87654321}
    for order in ("CM", "MC"):
        drafts = [a.resume(v, order, ["-?+", "M"], k) for k in a.CHOICES]
        assert len({x.rsplit("\n", 1)[0] for x in drafts}) == 1
        assert all("123.456789" not in drafts[i] for i in [0, 2])
        assert all("87.654321" not in drafts[i] for i in [0, 1])
        assert "123.456789" in drafts[1] and "87.654321" in drafts[2]
        assert a.inspect(
            json.loads(drafts[0].splitlines()[-2])["上班答卷"], order, draft=True
        ) == ["-?+", "M"]


def test_validation_and_failure_gate():
    v = {"cart": "fast", "outbound": "slow", "received": "open"}
    assert a.inspect(v, "CM", draft=False) == "-+?"
    assert a.inspect({**v, "ask": "first"}, "MC", draft=True) == ["-+?", "M"]
    assert a.inspect({**v, "ask": "stop"}, "CM", draft=True) == ["-+?", "logs"]
    with pytest.raises(ValueError):
        a.inspect({**v, "other": 0}, "MC", draft=True)
    rows = {j: {"marks": ["-+?", "M"]} for j in a.initial(1).jobs}
    rows["001"]["marks"] = None
    assert a.healthy(rows)
    stage = a.follow(1, rows)
    assert len(stage.jobs) == 69
    first = a.initial(1).jobs["001"][0]
    assert all(k != first for k, _ in stage.jobs.values())
    rows["002"]["marks"] = rows["003"]["marks"] = None
    assert not a.healthy(rows)
