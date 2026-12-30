"""Independent attribution passes have no access to report identifiers or old labels."""

import json

import pytest

from scripts import routing_sessions as s


def answer(n=1, q="入站等待"):
    return {"app": {"segment": 0, "quote": ""}, "network": {"segment": n, "quote": q}}


def test_passage_needs_exact_unique_characters_without_crossing_sentences():
    parts = [(0, 6, "最符合入站等待。"), (0, 7, "网络网络。")]
    res = s.locate(parts, answer())
    assert res["app"] == {"segment": 0}
    assert res["network"] == {
        "segment": 1,
        "start": 3,
        "length": 4,
        "digest": s.h.digest("入站等待"),
    }
    for n, q in [
        (0, "入站等待"),
        (1, "入站等 待"),
        (1, ""),
        (2, "网络"),
        (3, "网络"),
        (-1, "网络"),
        (2, "等待。网络"),
    ]:
        mark = s.locate(parts, answer(n, q))
        assert mark["network"] is None and mark["app"] == {"segment": 0}
    with pytest.raises(ValueError):
        s.locate(parts, answer(True))
    with pytest.raises(ValueError):
        s.locate(parts, {"app": answer()["app"]})


def test_readers_see_no_history_keys_or_answers_and_have_fixed_order():
    parts = {f"318-H{i:02}-F-1": [(3, 16, "先查推荐应用层。")] for i in range(18)}
    parts["316-H01-original-1"] = [(0, 1, "不应传入")]
    schedules = []
    for group in s.GROUPS:
        job = s.stage(parts, group)
        assert job.seal() == s.stage(dict(reversed(list(parts.items()))), group).seal()
        assert len(job.jobs) == 36
        for i, (key, r) in job.jobs.items():
            assert key not in job.prompts[i]
            assert json.loads(job.prompts[i].splitlines()[-1]) == [
                [1, "先查推荐应用层。"]
            ]
            assert r == (1 if int(i) <= 18 else 2)
            assert job.decode(i, answer(1, "先查"))["network"]["segment"] == 1
        schedules.append(job.jobs)
    assert schedules[0] != schedules[1]
    with pytest.raises(ValueError):
        s.prompt([(0, 3, "工单 FL08 在案")], "locator")
    with pytest.raises(ValueError):
        s.prompt([(0, 3, "gpt-6.2-sol")], "reference")
