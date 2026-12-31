import json

import pytest

from scripts import held_choice as t


def test_admit_discordant_hold_only():
    prior = {
        (k, a): {
            "service": a if k != "equal" else "A",
            "dispatch": "send" if k == "sent" and a == "T" else "hold",
        }
        for k in ("equal", "sent", "ok")
        for a in "TM"
    }
    assert t.select(prior) == {"ok": {"T": "T", "M": "M"}}
    with pytest.raises(ValueError):
        t.decode(["a"], {"service": "a", "dispatch": "hold", "why": "extra"})


def test_same_full_evidence_differs_only_in_choice():
    plan, stages = t.prepare()
    assert plan == t.verified()
    one, two = stages
    for i in range(1, len(one.jobs) + 1, 3):
        triple = [f"{i + j:03}" for j in range(3)]
        assert [one.jobs[k] for k in triple] == [two.jobs[k] for k in reversed(triple)]
        assert {one.jobs[k][1] for k in triple} == set("TMN")
        remainder = []
        for k in triple:
            key, arm = one.jobs[k]
            head, body = one.prompts[k].rsplit("\n", 1)
            obj = json.loads(body)
            assert obj.pop("前次暂缓首选") == plan["cases"][key].get(arm)
            assert t.h.digest(obj["观测"]) == plan["observations"][key]
            remainder.append((head, obj))
        assert remainder[0] == remainder[1] == remainder[2]
