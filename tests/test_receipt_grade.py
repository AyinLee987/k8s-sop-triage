import json

import pytest

from scripts import receipt_grade as r


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(
        r.q.grade,
        "_truth",
        lambda k: [
            {"decidable": True},
            *([{"decidable": False}] if k == "FV07" else []),
        ],
    )
    monkeypatch.setattr(r.q.grade, "prompt", lambda k, text: "anonymous " + text)
    monkeypatch.setattr(r.q.grade, "inspect", lambda k, answer: (k, answer))
    monkeypatch.setattr(
        r.q.sessions, "execute", lambda *_: pytest.fail("unexpected execution")
    )


def ballots():
    return {(k, a): "sample" for k in r.CASES for a in r.ARMS}


def grade(case, *, extra=0, mail="对"):
    causes = [["对", "对"]]
    if case == "FV07":
        causes.append(["对", mail])
    return {
        "causes": causes,
        "extra": extra,
        "success": not extra and mail in ("对", "如实未定"),
        "strict": not extra and mail == "对",
    }


def record(mark):
    return {
        "issue": "" if mark else "exit",
        "marks": mark,
        "usage": [30, 20, 10] if mark else None,
        "private": "omit",
    }


def test_seal_repetition_guard_and_blind_order(monkeypatch, tmp_path):
    answers = ballots()
    answers["FV03", "B"] = None
    task = r.stage(answers)
    assert len(task.jobs) == 10 and set(task.prompts.values()) == {"anonymous sample"}
    assert task.seal() == r.stage(dict(reversed(list(answers.items())))).seal()
    assert task.decode("001", 42) == (task.jobs["001"][0], 42)
    with pytest.raises(ValueError):
        r.assess(tmp_path, answers, expected="bad", run=True)
    assert not (tmp_path / r.FOLDER).exists()

    def fake(stage, folder, run):
        assert run and folder == tmp_path / r.FOLDER
        return {j: record(grade(k)) for j, (k, _, _) in stage.jobs.items()}

    monkeypatch.setattr(r.q.sessions, "execute", fake)
    expected = r.h.digest(task.seal())
    data = r.assess(tmp_path, answers, expected=expected, run=True)
    assert set(data) == {"jobs", "grades", "seal"} and "private" not in json.dumps(data)
    with pytest.raises(ValueError):
        r.assess(tmp_path, answers, expected=expected, run=True)
    report = r.summary(data)
    assert report["counts"]["B"]["unsubmitted"] == 1
    assert report["comparisons"]["C_B"]["FV03"]["success"] == "missing"
    assert report["cost"]["cache"] == 100 and report["cost"]["output"] == 200


def test_agreed_changes_and_disputes_are_distinct(monkeypatch, tmp_path):
    answers = ballots()

    def fake(task, folder, run):
        assert not run
        rows = {}
        for j, (case, arm, judge) in task.jobs.items():
            if case == "FV03":
                value = grade(case, extra=int(arm == "C" and judge == 2))
                if arm == "A" and judge == 1:
                    value = None
            else:
                value = grade(
                    case, extra=int(arm == "C"), mail="如实未定" if arm == "A" else "对"
                )
            rows[j] = record(value)
        return rows

    monkeypatch.setattr(r.q.sessions, "execute", fake)
    data = r.assess(tmp_path, answers, expected=r.h.digest(r.stage(answers).seal()))
    result = r.summary(data)
    assert result["cost"]["calls"] == 12 and result["cost"]["valid"] == 11
    assert result["counts"]["A"]["missing_votes"] == 1
    assert result["cases"]["FV03"]["C"]["disagreement"]
    assert result["cases"]["FV07"]["A"]["causes"][1]["undecided"] == "yes"
    before, after = (result["comparisons"][k] for k in ("B_A", "C_B"))
    assert before["FV03"]["success"] == "missing"
    assert after["FV03"]["success"] == after["FV03"]["extra"] == "split"
    assert before["FV07"]["success"] == "same"
    assert (
        before["FV07"]["strict"] == before["FV07"]["causes"][1]["mechanism"] == "gain"
    )
    assert after["FV07"]["success"] == "loss" and after["FV07"]["extra"] == "added"


def test_all_absent_keeps_six_slots_without_a_model(tmp_path):
    answers = dict.fromkeys(ballots())
    expected = r.h.digest(r.stage(answers).seal())
    result = r.summary(r.assess(tmp_path, answers, expected=expected))
    assert result["cost"]["calls"] == 0
    assert all(row["unsubmitted"] == 2 for row in result["counts"].values())
    assert result["cases"]["FV03"]["C"]["votes"] == [None, None]
