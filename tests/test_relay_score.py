"""Synthetic R344 reports only."""

import json
from copy import deepcopy

import pytest

from scripts.relay_score import RUNS, early, evaluate


@pytest.fixture
def cohort():
    initial = {
        "FL03-r1": ["cartservice"],
        "FL04-r1": ["recommendationservice"],
        "FL03-r2": [],
        "FL05-r1": ["db"],
    }
    truth = {k: ["db", "api"] for k in initial}
    final = {k: {r: ["api", "db"] for r in RUNS} for k in initial}
    for k in ("FL03-r1", "FL04-r1"):
        for r in ("A1", "A2", "C1", "C2"):
            final[k][r] = ["db"]
    return initial, final, truth


def test_opening_requires_two_different_questions(cohort):
    initial, _, truth = cohort
    initial["FL04-r1"] = None
    initial["FL03-r2"] = ["a", "b"]
    first = early(initial, truth)
    assert first["extra"] == 3 and first["extra_questions"] == ["FL03"]
    assert first["invalid_cases"] == ["FL04-r1"]
    assert not first["advance"]
    initial["FL04-r1"] = ["db", "new"]
    assert early(initial, truth)["advance"]


def test_unordered_exact_sets_and_slices(cohort):
    saved = deepcopy(cohort)
    result = evaluate(*cohort)
    assert cohort == saved and result == json.loads(json.dumps(result))
    assert result["complete"] and result["advance"]
    assert result["early"]["empty"] == 1 and result["early"]["questions"] == 3
    assert result["arms"]["B"]["exact"] == 4
    assert result["arms"]["A"]["missed"] == 2
    assert (
        result["arms"]["B"]["secondary"] == result["arms"]["B"]["secondary_total"] == 4
    )
    for comparison in result["vs"].values():
        assert comparison["gain"] == comparison["net"] == 2
        assert comparison["improved"] == ["FL03", "FL04"]
        assert comparison["by_question"]["FL05"] == 0
    assert result["slices"]["FL03-r1"]["initial"] == "named"
    assert result["slices"]["FL04-r1"]["B2"] == "absent"
    assert result["arms"]["B"]["cleared"] == 2


def test_question_net_offsets_and_each_comparator_required(cohort):
    _, final, _ = cohort
    final["FL03-r2"]["B1"] = ["db", "api", "extra"]
    final["FL03-r2"]["C1"] = ["api"]
    result = evaluate(*cohort)
    assert result["arms"]["B"]["disagree_cases"] == ["FL03-r2"]
    assert result["runs"]["B1"]["new"] == 1 and result["arms"]["B"]["new"] == 0
    assert result["vs"]["A"]["net"] == 1
    assert result["vs"]["A"]["improved"] == ["FL04"]
    assert result["vs"]["C"]["passed"]
    assert not result["advance"]


@pytest.mark.parametrize("field", ["lost_secondary", "added_extra"])
def test_object_safety_can_veto_a_net_improvement(cohort, field):
    _, final, _ = cohort
    row = final["FL05-r1"]
    row["A1"] = row["C1"] = ["api"]
    if field == "lost_secondary":
        row["B2"] = ["db"]
        object_name = "api"
    else:
        row["B1"] = row["B2"] = ["db", "api", "wrong"]
        object_name = "wrong"
    result = evaluate(*cohort)
    assert not result["advance"]
    for pair in result["vs"].values():
        assert pair["net"] == 2
        assert pair[field] == [["FL05-r1", object_name]]


def test_early_recurrence_is_by_report_and_object_not_service_only(cohort):
    _, final, _ = cohort
    for r in ("B1", "B2"):
        final["FL03-r1"][r] = ["cartservice", "new"]
        final["FL03-r2"][r] = ["cartservice"]
    result = evaluate(*cohort)
    b = result["arms"]["B"]
    assert b["persistent_items"] == [["FL03-r1", "cartservice"]]
    assert b["new_items"] == [["FL03-r1", "new"], ["FL03-r2", "cartservice"]]
    assert b["cleared_items"] == [["FL04-r1", "recommendationservice"]]
    assert result["slices"]["FL03-r1"]["B1"] == "named"


@pytest.mark.parametrize("arm", ["A2", "B2", "C2"])
def test_missing_in_either_direction_cannot_earn_or_cost_a_fix(cohort, arm):
    _, final, _ = cohort
    final["FL03-r1"][arm] = None
    result = evaluate(*cohort)
    assert not result["advance"] and not result["complete"]
    assert result["slices"]["FL03-r1"][arm] == "invalid"
    assert result["arms"][arm[0]]["cleared"] == 1
    for ref in ("A", "C"):
        if arm.startswith((ref, "B")):
            pair = result["vs"][ref]
            assert pair["unpaired"] == ["FL03-r1"]
            assert pair["gain_cases"] == ["FL04-r1"] and not pair["loss_cases"]


def test_no_repair_from_empty_and_no_advance_with_missing_initial(cohort):
    initial, final, _ = cohort
    initial["FL05-r1"] = None
    result = evaluate(*cohort)
    assert result["early"]["advance"] and not result["advance"]
    initial["FL05-r1"] = []
    final["FL03-r1"]["B1"] = []
    result = evaluate(*cohort)
    assert result["complete"] and not result["advance"]
    assert result["slices"]["FL03-r1"]["B1"] == "empty"
    assert result["arms"]["B"]["cleared"] == 1
    assert result["arms"]["B"]["empty"] == 1
    assert result["arms"]["B"]["disagree"] == 1


def test_missing_keys_and_duplicate_labels_rejected(cohort):
    initial, _, truth = cohort
    with pytest.raises(ValueError):
        evaluate(initial, {}, truth)
    with pytest.raises(ValueError):
        early(initial, {**truth, "FL03-r1": ["a", "a"]})
    with pytest.raises(ValueError):
        early(initial, {**truth, "FL03-r1": []})
