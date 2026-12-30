"""Keep author data and all observations when changing an item's placement."""

from collections import Counter

import pytest

from scripts import impact_whole as s


def test_conditions_share_papers_but_change_shuffle():
    keys = s.split.labels()
    assert Counter(k[:4] for k in keys.values()) == {"FL04": 24, "FL09": 8}
    for kind, conditions in (("grade", s.VERSIONS), ("review", s.ARMS)):
        jobs = s.design(kind)
        assert len(jobs) == 128
        assert Counter(tuple(v) for v in jobs.values()) == Counter(
            (k, a, r) for k in keys for a in conditions for r in (1, 2)
        )
        assert [v[-1] for v in jobs.values()] == [1] * 64 + [2] * 64
    assert [v[0] for v in s.design("grade").values()] != [
        v[0] for v in s.design("review").values()
    ]


def test_full_edit_only_removes_secondary_classification():
    obj = {
        "root_causes": [
            {"role": "primary", "object": "a"},
            {"role": "secondary", "object": "b", "evidence": ["raw", "counts"]},
        ],
        "explanation": "includes b",
        "not_causes": [],
        "unexplained": [],
    }
    fence = "\x60" * 3
    answer = "body\n\n" + fence + "json\n" + s.h.encode(obj) + "\n" + fence
    versions = s.contrasted(answer)
    assert versions["original"] == answer
    after, status = s.w.diagnosis_block(versions["annex"])
    assert status == "complete" and after == {
        **obj,
        "root_causes": obj["root_causes"][:1],
    }
    assert versions["annex"].startswith("body\n\n" + s.edit.NOTE)
    assert (
        s.h.encode({"object": "b", "evidence": ["raw", "counts"]}) in versions["annex"]
    )
    with pytest.raises(ValueError):
        s.contrasted(versions["annex"])


def test_extraction_has_no_grading_material():
    packets = {
        k: {
            "工单": "用户反馈：变慢，没有报错。",
            "初稿": [
                {"index": 1},
                {
                    "index": 2,
                    "role": "secondary",
                    "cause": k,
                    "explains": "still applies",
                },
            ],
        }
        for k in s.split.labels()
    }
    x = s.reviews(packets)
    for j, (k, arm, _) in x.jobs.items():
        assert x.prompts[j] == s.reg.prompt(packets[k], arm)
        assert s.grade.INSTRUCTIONS not in x.prompts[j]
    packets[next(iter(packets))]["工单"] = "用户反馈：出现下单失败。"
    with pytest.raises(ValueError):
        s.reviews(packets)
