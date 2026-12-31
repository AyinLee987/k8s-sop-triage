"""R405. Check that exactly the stored metric rows reach the solver."""

import json

import pytest

from scripts import ticket_first as t


def test_bound_only_to_visible_rows():
    d = t.prefix.verified()
    plan, task = t.build(d)
    assert plan == t.verified()
    assert plan["seal"]["effort"] == "high" and task.model == "gpt-6.2-sol"
    assert set(plan["names"]) == set(d["services"]) and len(plan["names"]) == 69
    assert len(task.jobs) == 78 and not d["added"] and not d["absent"]
    assert sorted(k for k, _ in task.jobs.values()) == [
        f"t{i:03d}" for i in range(13, 91)
    ]
    for j, (k, a) in task.jobs.items():
        p = d["pages"][k]
        assert p["samples"] == [600, 60]
        text = task.prompts[j]
        assert "在线购票系统" in text and "追踪" not in text and "trace" not in text
        assert json.loads(text.rsplit("\n", 1)[-1]) == {
            "候选": d["services"],
            "分界后累计秒数": {"60": {f: p[f] for f in ("samples", "metrics")}},
        }
        assert a == "first"


def test_prior_choice_requires_actual_traces():
    names = ["x"]
    page = {"samples": [600, 60], "metrics": [], "eligible": True, "hidden": "secret"}
    old = {"service": "x", "dispatch": "hold", "evidence": "secret"}
    with pytest.raises(ValueError):
        t.prompt(names, page, previous=old)
    text = t.prompt(names, page, [["op"]], old)
    assert "secret" not in text
    assert "补充追踪前的登记" in text


def test_no_input_ids():
    with pytest.raises(ValueError):
        t.prompt(["t027"], {"samples": [600, 60], "metrics": [], "eligible": True})
