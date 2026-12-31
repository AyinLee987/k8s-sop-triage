"""R403. Visibility, order and the exclusion of all future observations."""

import json
from collections import Counter
from itertools import permutations

import pytest

from scripts import handoff_second as r


@pytest.mark.parametrize("n", [1, 2, 5, 6, 7, 36, 87, 90])
def test_interleaving(n):
    keys = [str(i) for i in range(n)]
    jobs = r.schedule(keys)
    assert jobs == r.schedule(list(reversed(keys)))
    assert len(jobs) == 3 * n
    assert Counter(k for k, a in jobs.values()) == {k: 3 for k in keys}
    orders = []
    rows = list(jobs.values())
    for i in range(0, 3 * n, 3):
        block = rows[i : i + 3]
        assert len({k for k, a in block}) == 1
        order = tuple(a for k, a in block)
        assert sorted(order) == list("ABD")
        orders.append(order)
    counts = [orders.count(p) for p in permutations("ABD")]
    assert max(counts) - min(counts) <= 1


def test_empty_or_duplicate_ticket_rejected():
    for keys in ([], ["same", "same"]):
        with pytest.raises(ValueError):
            r.schedule(keys)


def fixtures():
    pages = {
        k: {
            str(w): {"metrics": [[f"x_{w}", 1.0]], "trace": [], "samples": [600, w]}
            for w in (60, 180, 600)
        }
        for k in ("x", "y", "z")
    }
    old = {
        "x": {"service": "srv1", "dispatch": "hold", "sha": "must not appear"},
        "y": None,
        "z": {"service": "srv2", "dispatch": "send", "evidence": "ignore this note"},
    }
    return {"services": ["srv1", "srv2"], "pages": pages}, old


def test_only_record_is_changed():
    data, old = fixtures()
    plan, task = r.build(data, old)
    assert len(plan["jobs"]) == 6 and plan["seal"]["effort"] == "high"
    assert plan["seal"]["model"] == "gpt-6.2-sol"
    for k in ("x", "z"):
        prompts = {
            arm: task.prompts[j] for j, (key, arm) in task.jobs.items() if key == k
        }
        assert prompts["B"] == prompts["D"]
        assert prompts["A"].rsplit("\n", 1)[0] == prompts["B"].rsplit("\n", 1)[0]
        a, b = [json.loads(prompts[f].rsplit("\n", 1)[1]) for f in ("A", "B")]
        assert a.pop("60秒登记") == {f: old[k][f] for f in ("service", "dispatch")}
        assert (
            a
            == b
            == {
                "候选": data["services"],
                "分界后累计秒数": {w: data["pages"][k][w] for w in ("60", "180")},
            }
        )
    data["pages"]["z"]["600"] = {}
    old["z"]["evidence"] = "a different string"
    assert r.build(data, old)[0] == plan
    old["z"]["dispatch"] = "hold"
    assert r.build(data, old)[0]["seal"]["sign"] != plan["seal"]["sign"]


def test_missing_ticket_fails():
    data, old = fixtures()
    del old["z"]
    with pytest.raises(ValueError):
        r.build(data, old)
