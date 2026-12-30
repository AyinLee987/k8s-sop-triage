"""A counterfactual cannot expose the grade, the trial name or the real previous action."""

from collections import Counter
from itertools import combinations

import pytest

from scripts import handoff_forks as q
from scripts import symptom_disagreement as a


def test_combinations_and_hidden_input():
    slots, _, _, _ = a.archive()
    indices = {k: x for k, x in slots.items() if x}
    jobs = q.design(indices)
    assert len(jobs) == len(set(map(tuple, jobs.values()))) == 238
    for k, ix in indices.items():
        moves = [op for n in range(len(ix) + 1) for op in combinations(ix, n)]
        assert Counter(
            (q.ARMS[arm], r) for name, arm, r in jobs.values() if name == k
        ) == Counter((m, r) for m in [None, *moves] for r in (1, 2))


def test_single_value_is_exposed(monkeypatch):
    paper = {
        "list": [{"role": "primary"}, {"role": "secondary"}, {"role": "secondary"}],
        "previous": [3],
    }
    monkeypatch.setattr(q.s.r, "packet", lambda p, arm: "separate")
    assert [q.prompt(paper, k).split(q.PREFIX)[1] for k in q.ARMS] == [
        "未提供",
        "[]",
        "[2]",
        "[3]",
        "[2,3]",
    ]
    assert len({q.prompt(paper, k).split(q.PREFIX)[0] for k in q.ARMS}) == 1
    assert "同一模型" not in q.INSTRUCTION
    for arm in q.ARMS:
        assert q.prompt(paper, arm) == q.prompt({**paper, "previous": []}, arm)
    assert paper["previous"] == [3]
    with pytest.raises(ValueError):
        q.view({"list": paper["list"][:2]}, "both")


def test_downstream_must_respond_to_displayed_action(monkeypatch):
    p = {
        "list": [{"role": "primary"}, {"role": "secondary"}],
        "previous": [2],
        "ticket": "用户反馈：样例用户加载反馈",
        "answer": "irrelevant",
    }
    p["list"][1]["explains"] = "另一条路径失败"
    x = {
        "items": [
            {
                "index": 2,
                "period": "prior",
                "link": "none",
                "target_quote": "用户加载反馈",
                "impact_quote": "另一条路径失败",
                "revision": "same",
                "move": True,
            }
        ]
    }
    monkeypatch.setattr(q.s.number.review, "revised", lambda *a: None)
    assert q.inspect(p, "two", x)["changes"] == []
    with pytest.raises(ValueError):
        q.inspect(p, "keep", x)
    x["items"][0]["revision"] = "change"
    assert q.inspect(p, "keep", x)["changes"] == [2]
    with pytest.raises(ValueError):
        q.inspect(p, "blind", x)
