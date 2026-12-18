"""Use original submitted JSON only inside the reviewers' private evidence."""

from copy import deepcopy

import pytest
from test_redecision_grades import _answer, _grades

from scripts import incident_archived as job
from scripts import incident_recheck as review
from scripts import redecision as trial
from triage import holmes_io, trajectory


@pytest.fixture(scope="module")
def originals():
    materials = job._materials()
    assert len(materials) == 6
    return materials


def test_original_json_aligned_despite_a_prior_non_json_block(originals):
    for case in ("FL03-r1", "FL09-r2", "FL10-r1"):
        left, right = (originals[case, arm] for arm in ("plain", "coached"))
        assert left["review"] == [] and len(right["review"]) == 1
        assert left == {**right, "review": []}
        raw = holmes_io.read_response(trial.trajectory_cost.DEFAULT / (case + ".json"))
        assert left["draft"] == trajectory.parse_report(raw)
        assert left.keys() == {"question", "events", "draft", "review"}
        if case == "FL10-r1":
            assert holmes_io.json_fence(raw["result"].strip()).blocks == 2


@pytest.mark.parametrize(
    "fault", ["conflicting_final", "mismatch", "tail", "second_answer", "no_fence"]
)
def test_never_substitute_a_different_final(fault):
    raw = holmes_io.read_response(trial.trajectory_cost.DEFAULT / "FL09-r2.json")
    history = holmes_io.evidence_history(raw)
    original = deepcopy(history)
    if fault == "conflicting_final":
        raw["result"] += "changed"
    elif fault == "mismatch":
        original[1]["content"] += "changed"
    else:
        text = raw["result"]
        if fault == "tail":
            text += "\n撤回决定"
        elif fault == "second_answer":
            text = "\x60\x60\x60json\n{}\n\x60\x60\x60\n" + text
        else:
            text = "plain text"
        raw["result"] = history[-1]["content"] = original[-1]["content"] = text
    with pytest.raises(ValueError):
        job._original(raw, original)


def test_only_returned_reviews_go_to_judge_and_evidence_edits_are_rejected(
    originals, tmp_path, monkeypatch
):
    monkeypatch.setattr(job, "_materials", lambda: originals)
    folder = tmp_path / "assignments"
    plan = job.distribute(folder)
    assert len(plan["tickets"]) == 6
    for token in plan["tickets"]:
        trial._write(folder / token / "answer.json", _answer("独立复核稿"))
    pairs = job.collect(folder, plan["binding"])
    assert all(set(p) == {"sid", "repeat", "prefix", "plain", "coached"} for p in pairs)
    out = tmp_path / "review"
    result = review.mark(pairs, out)
    assert result["distinct_answers"] == 3
    sheet = trial._read(out / "sheet.json")
    assert list(sheet["answers"].values()) == [_answer("独立复核稿")] * 3
    score = review.mark(pairs, out, _grades(sheet))
    assert score["events"]["pass"]["both"] == 3 and "draft" not in score["arms"]
    tampered = deepcopy(originals)
    tampered["FL09-r2", "plain"]["draft"]["explanation"] = "other"
    monkeypatch.setattr(job, "_materials", lambda: tampered)
    with pytest.raises(ValueError):
        job.collect(folder, plan["binding"])


def test_original_marks_are_joined_only_after_a_complete_independent_grade(
    tmp_path, monkeypatch
):
    from test_redecision_grades import _pair, _row

    pairs = [
        _pair("FL10", 1, "普通", "带建议"),
        _pair("FL03", 1, "同答", "同答"),
        _pair("FL09", 2, "普通", "带建议"),
    ]
    folder = tmp_path / "blind"
    review.mark(pairs, folder)
    sheet = trial._read(folder / "sheet.json")
    key = trial._read(folder / "key.json")
    grades = _grades(sheet)
    for link in key["pairs"].values():
        if link["sid"] in ("FL10", "FL03"):
            _row(grades, link["coached"])["extra"].append(
                {"object": "无关组件", "kind": "不存在的问题"}
            )
        if link["sid"] == "FL09":
            _row(grades, link["plain"])["extra"].append(
                {"object": "无关组件", "kind": "不存在的问题"}
            )

    with monkeypatch.context() as m:
        m.setattr(job, "_history", lambda: pytest.fail("early historical lookup"))
        with pytest.raises(ValueError):
            job.compare(pairs, folder, {**grades, "runs": grades["runs"][1:]})
        with pytest.raises(ValueError):
            job.compare(pairs[1:], folder, grades)

    result = job.compare(pairs[::-1], folder, grades)
    assert result["history"]["runs"] == 24 and result["history"]["passed"] == 16
    assert result["history"]["snapshot"]["files"] == 27
    for entry in result["pairs"]:
        assert entry["original_pass"] is (
            key["pairs"][entry["pair"]]["sid"] == "FL10"
        )
    plain, coached = (result["from_history"][arm] for arm in ("plain", "coached"))
    assert plain["both"] == 1 and plain["neither"] == 2
    assert coached["left_only"] == coached["right_only"] == 1
    assert coached["both"] == 0 and coached["neither"] == 1
    assert not any(sid in str(result) for sid in ("FL03", "FL09", "FL10"))
