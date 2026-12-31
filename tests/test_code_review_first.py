"""R406. One metric board, no hint of labels, queue or trace."""

import pytest

from scripts import code_review_first as r


def fixture(n):
    page = {
        "eligible": True,
        "samples": [600, 60],
        "metrics": [["ts-a_cpu", 12.34]],
        "trace": ["secret"],
        "emitter": "secret",
    }
    return {
        "services": ["ts-a", "ts-b"],
        "pages": {f"c{i:03}": dict(page) for i in range(n)},
    }


def test_blind():
    d = fixture(10)
    d["pages"]["c003"]["eligible"] = False
    plan, task = r.build(d)
    assert len(plan["jobs"]) == 9
    assert all(k != "c003" for k, a in task.jobs.values())
    assert plan["seal"]["model"] == "gpt-6.2-sol" and plan["seal"]["effort"] == "high"
    for j, (k, a) in task.jobs.items():
        assert (
            a == "first"
            and k not in task.prompts[j]
            and "secret" not in task.prompts[j]
        )
        assert task.prompts[j] == r.t.prompt(d["services"], d["pages"][k])


def test_material_gate():
    with pytest.raises(ValueError):
        r.build(fixture(4))
    data = fixture(5)
    data["pages"]["c000"]["metrics"] = [["c008", 0.2]]
    with pytest.raises(ValueError):
        r.build(data)


def test_all_real_screens():
    d = r.source.verified()
    assert set(d["services"]) == set(r.t.prefix.verified()["services"])
    assert len(r.build(d)[0]["jobs"]) == sum(p["eligible"] for p in d["pages"].values())
