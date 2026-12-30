"""Preserve R287 inputs and missing assignments across the six new investigations."""

import json
from collections import Counter

from scripts import selective_probe_sessions as s


def samples():
    return {
        key: {
            "ticket": s.base.hp.PROD_FRAME_V3 + "订单耗时过长。" + s.base.hp.FORMAT_V4,
            "answer": "原诊断" + str(i),
            "probe": {
                "interval_s": 165,
                "offsets": [[1, 1.5], [2, 2.5]],
                "rows": [
                    {
                        "service": "frontend",
                        "container": "main",
                        "mode": "grpc",
                        "status": "ok",
                        "success": 16,
                        "failed": 0,
                        "unknown": 0,
                        "slow": 14,
                    }
                ],
            },
            "choices": {"slow": ["not-shown"]},
            "baseline": {"unreleased": "not-shown"},
        }
        for i, key in enumerate(s.CASES)
    }


def test_matched_review_and_blind_grading_limits():
    assert s.rule() == s.RULE
    p = samples()
    stage = s.generate(p)
    assert Counter(tuple(v) for v in stage.jobs.values()) == Counter(
        (k, a, i) for k in p for a in ("A", "B", "C") for i in (1, 2)
    )
    assert stage.seal()["effort"] == "high"
    for j, (k, a, _) in stage.jobs.items():
        x = stage.prompts[j]
        assert "not-shown" not in x and k not in x
        content = json.loads(x.removeprefix(s.base.REQUEST))
        assert content["原稿"] == p[k]["answer"]
        assert ("成功中超过100ms次数" in x) == (a == "C")
        assert (content["附表"] is None) == (a == "A")
    answers = {
        tuple(job): "交班 " + str(i) for i, job in enumerate(stage.jobs.values())
    }
    answers.update({(k, "original", 1): p[k]["answer"] for k in p})
    g = s.grading(answers)
    assert len(g.jobs) == 84
    assert all(
        k[:4] not in g.prompts[j]
        and "not-shown" not in g.prompts[j]
        and s.base.LEGEND not in g.prompts[j]
        for j, (k, *_) in g.jobs.items()
    )
    assert g.seal()["effort"] == "high" and g.model != stage.model


def test_no_manufactured_grades_when_original_or_review_times_out():
    p = samples()
    p["FL10"]["answer"] = None
    stage = s.generate(p)
    assert len(stage.jobs) == 30
    jobs = {tuple(v): "复核" for v in stage.jobs.values()}
    jobs.update({(k, "original", 1): v["answer"] for k, v in p.items() if v["answer"]})
    jobs.pop(("FL08", "C", 1))
    g = s.grading(jobs)
    assert len(g.jobs) == 68
    rows = {j: {"issue": "events", "marks": None} for j in g.jobs}
    grid = s.base.grid(g.jobs, rows, cases=s.CASES)
    assert len(grid) == 6 and grid["FL10"]["original"] == [[None, None]]
    assert grid["FL08"]["C"] == [[None, None], [None, None]]
