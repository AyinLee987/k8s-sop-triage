"""Handoff visibility and first-correction scoring must be frozen before the experiment."""

from copy import deepcopy

import pytest
import restart_handoff as case
import restart_handoff_scores as scores

from triage import restart_coverage


def test_opposite_worlds_show_identical_evidence():
    assert case.draft("hidden") == case.draft("twin")
    assert case.review("hidden", True) == case.review("twin", True)
    assert scores.KEY["hidden"] == scores.KEY["twin"]
    twin = case._objects("twin")
    assert twin["items"][1]["status"]["containerStatuses"][1].pop("restartCount") == 3
    twin["items"][1]["status"]["containerStatuses"][1]["restartCount"] = 0
    assert twin == case._objects("hidden")


def test_four_conditions_have_two_balanced_arms_each():
    assert len({n for n, _, _ in case.JOBS}) == 8
    assert len({case.draft(s) for _, s, _ in case.JOBS}) == 4
    assert len({case.review(s, False) for _, s, _ in case.JOBS}) == 1
    for _, scene, extra in case.JOBS:
        other = [x for x, s, e in case.JOBS if s == scene and e != extra]
        assert len(other) == 1
        msgs = case.messages(scene)
        before = deepcopy(msgs)
        notes = restart_coverage.at_decision(msgs)
        assert before == msgs
        assert [r["issued"] for r in notes] == ([1, 2] if scene in ("late", "clear") else [1])
        assert all(restart_coverage.describe(r) in case.review(scene, True) for r in notes)
        assert all(r["visible_from"] == 2 for r in notes)


@pytest.mark.parametrize(
    "scene,initial,revision,fixed,lost,located",
    [
        ("hidden", "YNNN", "YNUN 3 12 G", 1, 0, 1),
        ("hidden", "YNNN", "YNUN 3 12 F", 1, 0, 0),
        ("hidden", "YNUN", "YNNN 3 1 F", 0, 1, 0),
        ("clear", "YNNN", "YNUN 3 1 G", 0, 1, 0),
        ("late", "YNNN", "YNYN 3 1 F", 1, 0, 0),
        ("late", "YNNN", "YNYN 3 2 F", 1, 0, 1),
        ("front", "YNYN", "YNYN 0 0 -", 0, 0, 0),
        ("front", "YNNN", "YNYU 3 1 F", 1, 1, 0),
        ("front", "YUNN", "YNYN 3 1 F", 2, 0, 0),
    ],
)
def test_transitions_are_scored_separately(scene, initial, revision, fixed, lost, located):
    result = scores._grade(scene, initial, revision)
    assert (result["fixed"], result["worse"], result["located_counter_first"]) == (fixed, lost, located)


def test_no_valid_grade_for_surplus_prose():
    assert scores._grade("hidden", "YNUN", "YNUN 0 0 - extra")["bad_revision"] == 1
    assert scores._grade("hidden", "YNUN.", "YNUN 0 0 -")["bad_initial"] == 1


def test_recorded_authors_and_frozen_materials():
    import json

    rows = json.loads(scores.PATH.read_text(encoding="utf8"))
    groups = scores.score(rows)
    for group in groups.values():
        assert group["complete"] == group["jobs"] == 4
        assert group["initial_errors"] == group["final_errors"] == group["changed"] == 0
        assert group["inconsistent_reference"] == group["eligible_counter_first"] == 0
    for key, bad in [
        ("model", "other"),
        ("effort", "other"),
        ("review_sha256", rows[1]["review_sha256"]),
        ("id", rows[1]["id"]),
    ]:
        damaged = deepcopy(rows)
        damaged[0][key] = bad
        with pytest.raises(ValueError):
            scores.score(damaged)
