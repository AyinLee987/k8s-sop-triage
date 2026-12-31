import json

import pytest

from scripts import dispatch_mask as m


def test_only_name_differs_and_second_pass_reverses():
    plan, stages = m.prepare()
    assert plan == m.verified()
    assert sum(row["prior"] is not None for row in plan["dispatches"].values()) == 2
    assert sum(v[1] == "A" for v in list(stages[0].jobs.values())[::2]) == 40
    for i in range(1, 161, 2):
        texts = {}
        ids = [f"{i:03}", f"{i + 1:03}"]
        assert [stages[0].jobs[j] for j in ids] == [
            stages[1].jobs[j] for j in reversed(ids)
        ]
        for j in ids:
            case, arm = stages[0].jobs[j]
            row = plan["dispatches"][case]
            text = stages[0].prompts[j]
            head, body = text.rsplit("\n", 1)
            obj = json.loads(body)
            assert set(obj) == {"候选", "派单", "观测"}
            assert obj.pop("派单") == (row["service"] if arm == "A" else None)
            assert m.h.digest(obj["观测"]) == row["observed"]
            texts[arm] = [head, obj]
        assert texts["A"] == texts["B"]


def test_prohibit_late_trace_and_surplus_fields():
    row = {
        "service": "cart",
        "series": "Q",
        "observed": {"metrics": [], "samples": [], "trace": []},
    }
    with pytest.raises(ValueError):
        m.prompt(["cart"], row, "B")
    for x in ({"service": "invalid"}, {"service": "cart", "extra": 1}, None):
        with pytest.raises(ValueError):
            m.decode(["cart"], x)
    assert m.decode(["cart"], {"service": m.UNSURE})["service"] == m.UNSURE
