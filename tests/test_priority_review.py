"""R311 entry checks. No model sessions are launched here."""

import json
from collections import Counter

from scripts import priority_review as r


def test_priority_review_assignments_are_blind_and_balanced():
    data = r.inputs()
    stage = r.reviews(data)
    assert r.h.digest(stage.seal()) == r.REVIEW
    assert r.rule() == r.GRADE_RULE
    assert Counter((n, arm) for n, arm, _ in stage.jobs.values()) == Counter(
        {(k, a): 2 for k in data for a in r.ARMS}
    )
    assert sum(len(p["查询记录"]["记录"]) for p in data.values()) == 419
    for k, p in data.items():
        a, b = [
            json.loads(r.prompt(p, arm).removeprefix(r.REQUEST + "\n"))
            for arm in r.ARMS
        ]
        assert a.pop("查询记录") is None
        rows = b.pop("查询记录")["记录"]
        assert rows and a == b
        for value in (r.prompt(p, "A"), r.prompt(p, "B")):
            assert k not in value and k[:4] not in value
            assert "sop-lab-" not in value and "grades_final" not in value


def test_dangling_references_stay_out_of_verified_citations():
    x = {"原稿": "short quote", "查询记录": {"记录": {"L001": [2, "svc", "查空"]}}}
    y = {
        "action": "保留",
        "quote": "quote",
        "basis": "read",
        "references": ["L001"],
        "report": "unfinished",
    }
    assert r.decode(x, "A", y)["refs"] is None
    assert r.decode(x, "B", y)["refs"] == ["L001"]
    assert r.decode(x, "B", {**y, "references": ["L001", "L001"]})["refs"] is None
    assert not r.decode(x, "B", {**y, "quote": "not present"})["quote"]


def test_grade_inputs_contain_one_answer_but_no_routing_information():
    answers = {(k, "O", 1): p["原稿"] for k, p in r.inputs().items()}
    stage = r.grades(answers)
    assert len(stage.jobs) == 30
    assert stage.model == "gpt-6.3-astra" and stage.seal()["effort"] == "high"
    assert len(set(stage.prompts.values())) == 15
    assert all(
        "查询记录编号" not in s and r.LEGEND not in s and r.REQUEST not in s
        for s in stage.prompts.values()
    )
