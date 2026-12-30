"""Hold the ticket, report, and quoted movement instruction constant across scopes."""

from collections import Counter

from scripts import impact_split as q


def fake():
    return {
        "工单": "sample",
        "初稿": [
            {
                "object": "frontend",
                "cause": "something",
                "role": "primary",
                "index": 1,
                "explains": "surface",
            },
            {
                "object": "paymentservice",
                "cause": "an independent effect",
                "role": "secondary",
                "index": 2,
                "explains": "one HTTP 500",
            },
        ],
    }


def test_modes():
    item = fake()
    for m in q.MODES:
        assert q.prompt(item, "outcome", m).replace(q.RULE + "\n", "") == q.prompt(
            item, "scope", m
        )
    first = q.prompt(item, "scope", "slow")
    assert first.replace("失败不在", "失败也在") == q.prompt(item, "scope", "both")
    assert q.prompt(item, "scope", "original") == q.base.prompt(item, "S")
    assert item == fake()


def test_separate_without_rewriting_evidence():
    data = fake()
    marks = q.validate(
        data,
        {
            "first": 2,
            "moves": [
                {
                    "index": 2,
                    "quote": "one HTTP 500",
                    "basis": "only the independent symptom",
                }
            ],
        },
    )
    assert q.base.partition(data, marks) == ([data["初稿"][0]], [data["初稿"][1]])


def test_always_keep_and_always_move_do_not_count_as_success():
    jobs = q.design()
    assert len(jobs) == len({tuple(v) for v in jobs.values()}) == 192
    assert Counter(mode for _, mode, _, _ in jobs.values()) == Counter(
        original=128, slow=32, both=32
    )
    rows = {
        j: {
            "issue": "",
            "marks": {"first": 2 if a == "scope" or m == "slow" else 0},
            "usage": [10, 3, 0],
        }
        for j, (_, m, a, _) in jobs.items()
    }
    data = q.summarize(rows)
    assert data["scores"]["scope"]["both"] == []
    assert len(data["scores"]["outcome"]["both"]) == 8
    assert data["scores"]["outcome"]["trials"][0]["cpu"] == {"keep": 24}
    assert q.decision({"issue": "exit", "marks": None}) == "missing"
