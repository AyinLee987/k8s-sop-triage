from copy import deepcopy

import pytest

from scripts import history_edits as t
from scripts import history_variants as v
from triage.holmes_io import diagnosis_block


@pytest.fixture
def paper():
    rows = [
        {"role": "primary", "cause": "x", "object": "a"},
        {
            "role": "secondary",
            "cause": "y",
            "object": "a",
            "evidence": ["before", "after"],
        },
        {"role": "secondary", "cause": "z", "object": "b"},
    ]
    block = {
        "root_causes": rows,
        "explanation": "ok",
        "unexplained": [],
        "not_causes": [{"object": "other", "why": "ok"}],
    }
    return {
        "ticket": "scope",
        "list": rows,
        "answer": "original\r\n\r\n```json\r\n" + t.h.encode(block) + "\r\n```\r\n",
    }


def test_edit(paper):
    original = deepcopy(paper)
    assert t.materialize(paper, []) == paper["answer"]
    revised = t.materialize(paper, [2])
    obj, state = diagnosis_block(revised)
    assert state == "complete"
    old = diagnosis_block(paper["answer"])[0]
    assert obj == {**old, "root_causes": [paper["list"][0], paper["list"][2]]}
    assert revised.startswith("original") and t.NOTE in revised
    assert '"evidence":["before","after"]' in revised
    assert revised.count('"role":"secondary"') == 1
    assert paper == original
    assert t.materialize(paper, [2, 3]) == t.materialize(paper, [3, 2])


@pytest.mark.parametrize(
    "move", [[1], [True], [2, 2], [0], [4], [-1], ["2"], "2", None, [2.0]]
)
def test_reject_invalid(paper, move):
    with pytest.raises(ValueError):
        t.materialize(paper, move)


def test_untrusted_action(paper):
    with pytest.raises(ValueError):
        t.inspect([2], {"move": [2], "other": []})
    paper["list"][0]["cause"] = "other"
    with pytest.raises(ValueError):
        t.materialize(paper, [2])


def test_message(paper):
    cues = [
        {"index": 0, "section": "body", "quote": "in body", "why": "body reason"},
        {"index": 2, "section": "list", "quote": "in list", "why": "table reason"},
    ]
    a, b, c, d = (t.prompt(paper, cues, x) for x in "ABCD")
    assert a != b and "提醒核对的次因序号" not in a and "提醒核对的次因序号" in b
    assert all("in list" not in x and "in body" not in x for x in (a, b))
    assert "in body" not in c and "table reason" in c
    assert "body reason" in d and "table reason" in d
    assert t.numbers(cues) == [2]


def test_common_inputs():
    eligible = {"01": [], "02": [2], "03": [2], "04": [2]}
    cues = {
        "01": [],
        "02": [],
        "03": [{"section": "list", "index": 2}],
        "04": [{"section": "body", "index": 0}],
    }
    jobs = t.design(eligible, cues)
    assert len(jobs) == 12
    actions = {k: [2] if a in "AD" else [] for k, (_, a, _) in jobs.items()}
    plan = v.plan(eligible, cues, actions)
    assert all(not x for x in plan["01"].values())
    assert plan["02"]["D2"] == plan["02"]["A2"] == [2]
    assert plan["03"]["D1"] == plan["03"]["C1"] == []
    assert plan["03"]["E"] == [2] and plan["04"]["E"] == []
    assert v.variants(plan) == {
        "01": [()],
        "02": [(), (2,)],
        "03": [(), (2,)],
        "04": [(), (2,)],
    }
    pairs = v.design(plan)
    assert len(pairs) == 14
    assert pairs == v.design(plan)
    assert {(s, tuple(m)) for s, m, r in pairs.values() if r == 1} == {
        (s, tuple(m)) for s, m, r in pairs.values() if r == 2
    }
    actions.pop("001")
    with pytest.raises(ValueError):
        v.plan(eligible, cues, actions)
