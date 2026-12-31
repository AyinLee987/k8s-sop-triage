import pytest

from scripts import cart_log_plan as p


def test_manifest_and_availability():
    d = p.verified()
    cases = d["inputs"]
    assert len(cases) == 12 and sum(v["late"] for v in cases.values()) == 4
    assert {v["seq"] for v in cases.values()} == {17, 20, 49, 52, 65, 68, 97, 100}
    pages = p.cards(cases)
    for k, case in cases.items():
        for n, visible in enumerate(case["visible"]):
            many = pages[k, "all", n]["购物车完成日志"]
            same = pages[k, "same", n]["购物车完成日志"]
            assert len(many) == 7 + int(visible)
            assert len(same) == int(visible)
            assert same == [q for q in many if q["请求号"] == case["target"]]
            if visible:
                assert ("outer" if same[0]["处理毫秒"] < 100 else "inner") == case[
                    "expected"
                ]
        if case["late"]:
            assert pages[k, "all", 1] == pages[k[:-1], "all", 1]
            assert (
                pages[k, "all", 0]["购物车完成日志"]
                == pages[k[:-1], "all", 0]["购物车完成日志"][:-1]
            )


def test_front_skips_invalid_and_keeps_own_initial():
    d = p.verified()
    jobs = d["order"][1]
    prior = {
        tuple(label): {
            "priority": "outer",
            "located": "unknown",
            "redis": "no",
            "record": "none",
        }
        for label in jobs[1:]
    }
    prior[tuple(jobs[1])]["priority"] = "inner"
    task = p.stage(d["inputs"], jobs, 1, prior)
    assert len(task.jobs) == 23 and jobs[0] not in task.jobs.values()
    assert sum('"priority":"inner"' in text for text in task.prompts.values()) == 1
    assert all(
        "初报" in text and "expected" not in text for text in task.prompts.values()
    )


def test_marks_exclude_private_text():
    row = {
        "priority": "inner",
        "located": "unknown",
        "redis": "no",
        "record": "none",
        "evidence": "缺少本次请求的完成日志。",
    }
    assert p.mark(row).keys() == {*p.FIELDS, "sha"}
    with pytest.raises(ValueError):
        p.mark(dict(row, record="first"))
