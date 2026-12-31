import json

import pytest

from scripts import skip_live_sessions as s


def test_judge_uses_each_actual_service_set_and_decidability():
    assert (
        s.rules() == "a9c8255572e0ea6b11ab91696864f92e62ae678bb09a6eecf1bf4c66fd78d616"
    )
    answers = {
        (k, a, i): "gpt-6.2-sol 现有资料不足。"
        for k in s.CASES
        for a, i in (("original", 1), ("G", 1), ("G", 2))
    }
    stage = s.grades(answers)
    assert len(stage.jobs) == 12 and stage.model == "gpt-6.3-astra"
    for j, (k, _, _, _) in stage.jobs.items():
        text = stage.prompts[j]
        assert k not in text and "gpt-6.2-sol" not in text
        data = json.loads(text.removeprefix(s.q.grade.INSTRUCTIONS))
        assert data["targets"] == (
            ["checkoutservice"] if k == "FV03" else ["currencyservice", "emailservice"]
        )
    assert not s.q.grade._truth("FV07")[1]["decidable"]
    with pytest.raises(ValueError):
        s.grades({("FL08", "original", 1): "资料不足。"})


def test_shadow_reviews_are_blind_to_the_skip(monkeypatch):
    monkeypatch.setattr(s.old, "prompt", lambda item, arm: item["report"] + arm)
    p = {
        k: {"eligible": True, "decision": {"send": {"C": False}}, "report": "mock"}
        for k in s.CASES
    }
    task = s.revisions(p)
    assert task.model == "gpt-6.2-sol"
    assert set(map(tuple, task.jobs.values())) == {
        (k, "G", i) for k in p for i in (1, 2)
    }
    assert set(task.prompts.values()) == {"mockG"}
    p["FV07"]["eligible"] = False
    assert len(s.revisions(p).jobs) == 2
    p["FV03"]["eligible"] = False
    assert not s.revisions(p).jobs


def test_never_dispatch_a_stage_twice(tmp_path):
    target = s.grades({("FV03", "original", 1): "资料不足。"})
    with pytest.raises(ValueError):
        s.play(target, tmp_path, True)


def test_only_new_work_creates_a_parent(monkeypatch, tmp_path):
    target = s.grades({("FV03", "original", 1): "资料不足。"})
    folder = tmp_path / s.FOLDER / "grades"
    assert s.play(s.grades({}), folder, True) == ({}, {})
    assert not folder.parent.exists()

    def dispatch(stage, where, run):
        assert stage is target and where == folder and run
        where.mkdir()
        return {}, {}

    monkeypatch.setattr(s.old.s, "session", dispatch)
    s.play(target, folder, True)
    with pytest.raises(ValueError):
        s.play(target, folder, True)


def test_judging_requires_the_previously_sealed_rewrites(tmp_path, monkeypatch):
    plan = {"x": 1}
    monkeypatch.setattr(s, "grade_inputs", lambda *args: (s.grades({}), plan))
    for expected in (None, s.h.digest({"x": 2})):
        with pytest.raises(ValueError):
            s.execute(tmp_path, {}, run=True, expected=expected)
    assert s.execute(tmp_path, {}, run=True, expected=s.h.digest(plan)) == {
        **plan,
        "grades": {},
    }
    assert not (tmp_path / s.FOLDER).exists()
