import json
from collections import Counter

from scripts import outer_review as r


def test_pairs_differ_only_in_displayed_bounds():
    plan, tasks = r.prepare()
    assert plan == r.verified()
    _, old = r.old.prepare()
    original = {k: old.prompts[j] for j, (k, a) in old.jobs.items() if a == "B"}
    for stage in tasks.values():
        prompts = {(k, a): stage.prompts[j] for j, (k, a) in stage.jobs.items()}
        assert len(prompts) == 39
        for k, panel in plan["panels"].items():
            assert prompts[k, "A"] == original[k]
            blocked, shown = [prompts[k, a].rsplit("\n", 1) for a in "BC"]
            assert blocked[0] == shown[0] == prompts[k, "A"] + "\n" + r.NOTE
            obj = json.loads(shown[1])
            assert obj == panel
            for name in ("前窗", "后窗"):
                assert len(obj[name]["上下界"]) == 2
                obj[name]["上下界"] = None
            assert obj == json.loads(blocked[1])
            assert k not in shown[0] and "补充追踪前的登记" not in shown[0]


def test_randomization_balances_first_position():
    keys = list("abcdefghijklm")
    a, b = [r.order(keys, s) for s in (r.SEED, r.SEED + 1)]
    assert a != b and a == r.order(keys, r.SEED)
    for jobs in (a, b):
        assert sorted(Counter(arm for k, arm in list(jobs.values())[::3]).values()) == [
            4,
            4,
            5,
        ]
