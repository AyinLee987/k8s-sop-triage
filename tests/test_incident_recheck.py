"""Hold each draft fixed and compare both reviewers without showing the arm to the judge."""

import json
from copy import deepcopy

import pytest
from test_redecision_grades import _answer, _grades, _pair

from scripts import incident_recheck as job
from scripts import redecision as trial
from triage import redecision_grades as blind


def test_three_paths_can_share_one_grade_without_sharing_state():
    shared = {**_pair(left="甲", right="甲"), "draft": _answer("甲")}
    other = {**_pair("FL03", left="丙", right="丁"), "draft": _answer("乙")}
    sheet, key = blind.prepare([shared, other], seed=101)
    assert len(sheet["answers"]) == 4
    grades = _grades(sheet)
    link = next(p for p in key["pairs"].values() if p["sid"] == "FL03")
    for row in grades["runs"]:
        if row["run"] in {link["draft"], link["plain"]}:
            row["extra"] = [{"object": "other", "kind": "不存在的问题"}]
    result = blind.score(sheet, key, grades)
    assert result["arms"]["draft"]["pass"] == result["arms"]["plain"]["pass"] == 1
    assert result["arms"]["coached"]["pass"] == 2
    assert result["events"]["pass"]["right_only"] == 1
    assert result["from_draft"]["plain"]["pass"]["right_only"] == 0
    assert result["from_draft"]["coached"]["pass"]["right_only"] == 1
    assert result["from_draft"]["coached"]["extra"]["left_only"] == 1
    assert result["distinct_answers"] == 4 and result["runs_per_arm"] == 2
    assert "draft" not in sheet and "coached" not in sheet and "plain" not in sheet
    with pytest.raises(ValueError):
        blind.prepare([shared, _pair("FL03")], seed=100)
    key["pairs"]["P1"].pop("draft")
    with pytest.raises(ValueError):
        blind.score(sheet, key, grades)


def test_candidates_are_selected_by_visible_evidence():
    data = job._sample()
    assert {k: len(v[0]["events"]) for k, v in data.items()} == {
        "FL03-r1": 51,
        "FL09-r2": 29,
        "FL10-r1": 38,
    }
    assert all("review" not in p and "draft" not in p for p, _ in data.values())


@pytest.fixture
def study(tmp_path, monkeypatch):
    data = job._sample()
    monkeypatch.setattr(job, "_sample", lambda: data)
    initial, reviews = tmp_path / "first", tmp_path / "next"
    start = job.drafts(initial)
    for ticket in start["tickets"]:
        trial._write(initial / ticket / "answer.json", _answer("初稿"))
    assigned = job.reviews(initial, start["binding"], reviews)
    assert len(assigned["tickets"]) == 6
    for ticket in assigned["tickets"]:
        path = reviews / ticket
        packet = trial._read(path / "packet.json")
        assert packet["draft"] == _answer("初稿")
        trial._write(
            path / "answer.json", _answer("复核稿" if packet["review"] else "初稿")
        )
    return initial, start["binding"], reviews, assigned["binding"]


def test_same_draft_same_events_and_recheck_bound_to_initial(study, tmp_path):
    initial, _, folder, _ = study
    mapping = trial._read(folder / "private.json")
    by_case = {}
    for name, row in mapping.items():
        packet = trial._read(folder / name / "packet.json")
        note = packet.pop("review")
        assert bool(note) == (row["role"] == "coached")
        assert packet == by_case.setdefault(row["case"], packet)
    assert len(by_case) == 3
    pairs = job.collect(*study)
    assert all(p["plain"] == p["draft"] != p["coached"] for p in pairs)
    out = tmp_path / "sheet"
    receipt = job.mark(pairs, out)
    assert receipt["distinct_answers"] == 6
    published = trial._read(out / "sheet.json")
    grades = _grades(published)
    assert job.mark(pairs, out, grades)["events"]["pass"]["both"] == 3
    changed = deepcopy(pairs)
    changed[0]["draft"] = _answer("后改")
    with pytest.raises(ValueError):
        job.mark(changed, out, grades)
    path = next(initial.glob("*/answer.json"))
    path.write_text(json.dumps(_answer("后改")), encoding="utf8")
    with pytest.raises(ValueError):
        job.collect(*study)


@pytest.mark.parametrize("fault", ["draft", "review", "answer", "omitted", "duplicate"])
def test_publication_refuses_to_drop_a_reviewer_or_change_their_evidence(study, fault):
    initial, binding, folder, review_binding = study
    if fault in ("draft", "review"):
        target = initial if fault == "draft" else folder
        path = next(target.glob("*/packet.json"))
        packet = trial._read(path)
        packet["events"][0]["reply"] = "changed"
        path.write_text(json.dumps(packet), encoding="utf8")
    elif fault == "answer":
        path = next(folder.glob("*/answer.json"))
        path.write_text('{"root_causes":[],"arm":"plain"}', encoding="utf8")
    else:
        path = folder / "private.json"
        plan = trial._read(path)
        first, second = list(plan)[:2]
        if fault == "omitted":
            del plan[second]
        else:
            plan[second] = plan[first]
        path.write_text(json.dumps(plan), encoding="utf8")
        review_binding = trial.digest(plan)
    with pytest.raises(ValueError):
        job.collect(initial, binding, folder, review_binding)
