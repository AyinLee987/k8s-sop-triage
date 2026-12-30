"""Verify the change of one sentence and complete pairing before contacting a model."""

import json
from collections import Counter

import pytest

from scripts import endpoint_cue as q


def example():
    return {
        "ticket": q.v.hp.PROD_FRAME_V3 + q.v.hp.FORMAT_V4,
        "answer": "观察到服务异常。",
        "probe": {
            "offsets": [[1, 2], [1, 2]],
            "interval_s": 180,
            "rows": [
                {
                    "service": "cartservice",
                    "container": "server",
                    "mode": "grpc",
                    "status": "ok",
                    "success": 16,
                    "failed": 0,
                    "unknown": 0,
                    "slow": 14,
                }
            ],
        },
    }


def test_only_one_instruction_and_one_column():
    row = example()
    arms = {}
    for arm in q.ARMS:
        p = q.prompt(row, arm)
        assert p.count(q.CUE) == int(arm.endswith("+"))
        assert p.replace("\n" + q.CUE, "") == q.v.prompt(row, arm[0])
        arms[arm] = json.loads(p.splitlines()[-1])
    for suffix in ("", "+"):
        a, b, c = [arms[k + suffix] for k in "ABC"]
        assert c["附表"]["rows"]["E01"].pop("成功中超过100ms次数") == 14
        assert c == b
        b["附表"] = None
        assert b == a
    row["answer"] += q.CUE
    with pytest.raises(ValueError):
        q.prompt(row, "A")


def test_balance_and_anonymous_grading():
    papers = {k: {**example(), "answer": f"观察 {i}"} for i, k in enumerate(q.CASES)}
    stage = q.reviews(papers)
    assert stage.seal() == q.reviews(dict(reversed(list(papers.items())))).seal()
    assert len(stage.jobs) == 60
    assert set(Counter(stage.prompts.values()).values()) == {2}
    for k in q.CASES:
        for i in (1, 2):
            assert sorted(
                a for case, a, r in stage.jobs.values() if case == k and r == i
            ) == sorted(q.ARMS)
    with pytest.raises(ValueError):
        q.grades({("FL01", "W", 1): {"report": "文本"}})
    grade = q.grades(
        {
            tuple(r): {"report": "同一份答案", "basis": "私有说明"}
            for r in stage.jobs.values()
        }
    )
    assert len(grade.jobs) == 120 and len(set(grade.prompts.values())) == 5
    for j, (k, _, _, _) in grade.jobs.items():
        assert grade.prompts[j] == q.v.grade.prompt(k, "同一份答案")


def test_missing_review_and_failed_grade():
    empty = {"issue": "exit", "marks": None}
    ok = {"issue": "", "marks": {"value": 1}}
    review = dict.fromkeys(q.dispatches(), empty)
    review["001"] = ok
    k, a, n = q.dispatches()["001"]
    jobs = {"001": [k, a, n, 2], "002": [k, a, n, 1]}
    results = {"001": empty, "002": ok}
    scores = q.grid(review, jobs, results)
    assert scores[k][a][n - 1] == [ok["marks"], None]
    assert (
        sum(
            x is None
            for case in scores.values()
            for pairs in case.values()
            for pair in pairs
            for x in pair
        )
        == 119
    )
    jobs["001"] = jobs["002"]
    with pytest.raises(ValueError):
        q.grid(review, jobs, results)
    with pytest.raises(ValueError):
        q.grid(review, {}, {})


def test_reject_if_not_frozen(tmp_path):
    stage = q.reviews(
        {k: {**example(), "answer": f"观察 {i}"} for i, k in enumerate(q.CASES)}
    )
    with pytest.raises(ValueError):
        q.receive(tmp_path, stage, True)
    assert not (tmp_path / "cue290").exists()
