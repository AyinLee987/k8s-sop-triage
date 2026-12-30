"""R287. Identical paired packets except for released probe information."""

import json
from collections import Counter
from copy import deepcopy

import pytest

from scripts import ticket_probe_review as q
from scripts import ticket_probe_score as score


def papers():
    data = {
        "ticket": q.hp.PROD_FRAME_V3 + "描述\n" + q.hp.FORMAT_V4,
        "probe": {
            "interval_s": 180,
            "offsets": [[-1, 0.2], [1, 2]],
            "rows": [
                {
                    "service": "frontend",
                    "container": "main",
                    "mode": "grpc",
                    "status": "ok",
                    "success": 18,
                    "failed": 0,
                    "unknown": 0,
                    "slow": 9,
                    "pod": "private",
                },
                {
                    "service": "frontend",
                    "container": "other",
                    "mode": "none",
                    "status": "no_probe",
                    "success": None,
                    "failed": None,
                    "unknown": None,
                    "slow": None,
                },
            ],
        },
    }
    return {k: {**deepcopy(data), "answer": f"观察 {i}"} for i, k in enumerate(q.CASES)}


def test_base_plus_one_measurement():
    data = papers()["FL04"]
    a, b, c = [
        json.loads(q.prompt(data, arm).removeprefix(q.REQUEST)) for arm in q.ARMS
    ]
    right = c["附表"]["rows"]
    assert [r.pop("成功中超过100ms次数") for r in right.values()] == [9, None]
    assert b == c
    assert "private" not in q.prompt(data, "C")
    assert "100ms" not in q.h.encode(b["附表"])
    assert a["附表"] is None
    b["附表"] = None
    assert a == b
    data["probe"]["rows"][0]["slow"] = 14
    assert (
        json.loads(q.prompt(data, "B").removeprefix(q.REQUEST))["附表"]["rows"] == right
    )
    assert q.panel(data["probe"], "C")["rows"] != right


def test_balance_and_manual_labels():
    data = papers()
    stage = q.reviews(data)
    assert stage.seal() == q.reviews(data).seal()
    assert stage.model == "gpt-6.2-sol"
    assert len(stage.jobs) == 30
    assert set(Counter(stage.prompts.values()).values()) == {2}
    assert {tuple(x) for x in stage.jobs.values()} == {
        (k, a, i) for k in q.CASES for a in q.ARMS for i in (1, 2)
    }
    for j, (k, _, _) in stage.jobs.items():
        assert k not in stage.prompts[j]
    data["FL01"]["answer"] = None
    assert len(q.reviews(data).jobs) == 24
    data["FL09"]["answer"] += " FL09 "
    with pytest.raises(ValueError):
        q.reviews(data)


@pytest.mark.parametrize(
    "refs,valid",
    [([], True), (["E01", "E02"], True), (["E02", "E02"], False), (["E10"], False)],
)
def test_separate_bad_citation_from_delivered_answer(refs, valid):
    data = papers()["FL04"]
    result = {
        "quote": "另一个观察",
        "action": "保留",
        "basis": "理由",
        "references": refs,
        "report": "无法判断",
    }
    x = q.inspect(data, "C", result)
    assert (x["refs"] == refs) is valid
    assert not x["located"] and x["chars"] == 4
    result["quote"] = "观察"
    assert q.inspect(data, "B", result)["located"]
    result["quote"] = ""
    result["references"] = ["E01"]
    x = q.inspect(data, "A", result)
    assert x["located"] is x["refs"] is None


def test_grade_mask_and_pair_boundaries():
    answers = {
        (k, a, i): "匿名答卷"
        for k in q.CASES
        for a in ("original", *q.ARMS)
        for i in ((1,) if a == "original" else (1, 2))
    }
    stage = q.grades(answers)
    assert stage.model == "gpt-6.3-astra"
    assert len(stage.jobs) == 70 and len(set(stage.prompts.values())) == 5
    assert (
        next(iter(stage.jobs.values()))[-1] == 1
        and list(stage.jobs.values())[35][-1] == 2
    )
    for j, (k, a, i, _) in stage.jobs.items():
        assert stage.prompts[j] == q.grade.prompt(k, answers[k, a, i])
        assert k not in stage.prompts[j]
    empty = score.summarize(q.grid({}, {}))
    assert empty["totals"]["original"]["missing"] == 10
    assert empty["totals"]["C"]["missing"] == 20
    row = {"causes": [["对", "对"]], "extra": 0, "success": True, "strict": True}
    jobs = {"001": ["FL01", "C", 2, 1]}
    grid = q.grid(jobs, {"001": {"marks": row, "issue": ""}})
    assert grid["FL01"]["C"] == [[None, None], [row, None]]
    assert score.summarize(grid)["totals"]["C"]["missing"] == 19


def test_reject_repeated_and_out_of_range_votes():
    key = ["FL04", "A", 2, 1]
    row = {"marks": None, "issue": "exit"}
    with pytest.raises(ValueError):
        q.grid({"001": key, "002": key}, {"001": row, "002": row})
    with pytest.raises(ValueError):
        q.grid({"001": ["FL01", "original", 2, 2]}, {"001": row})
    with pytest.raises(ValueError):
        q.grid({"001": key}, {"001": {"marks": None, "issue": ""}})
