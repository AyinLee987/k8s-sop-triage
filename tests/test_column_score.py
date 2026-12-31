"""Synthetic R348 comparisons only."""

import json
from copy import deepcopy

import pytest

from scripts.column_score import RUNS, evaluate


@pytest.fixture
def study():
    truth = {
        "X-r1": ["db", "cart"],
        "X-r2": ["db", "cart"],
        "Y-r1": ["catalog"],
        "Z-r1": ["mail"],
    }
    targets = {"X-r1": "cart", "X-r2": "cart", "Y-r1": "catalog", "Z-r1": None}
    final = {k: {r: list(reversed(v)) for r in RUNS} for k, v in truth.items()}
    for arm in ("A", "C"):
        final["X-r1"][arm + "1"] = ["db"]
        final["Y-r1"][arm + "2"] = []
    return final, truth, targets, ["X-r1"]


def test_unordered_stable_sets_and_subgroups(study):
    before = deepcopy(study)
    out = evaluate(*study)
    assert out == json.loads(json.dumps(out)) and study == before
    assert out["advance"] and out["complete"] and not out["vs"]["B"]["passed"]
    d, a = out["arms"]["D"], out["arms"]["A"]
    assert d["cpu"] == 3 and d["secondary"] == d["secondary_total"] == 2
    assert d["groups"]["double"]["exact"] == 2
    assert d["groups"]["non_cpu"]["exact"] == 1
    assert a["groups"]["development"]["cpu"] == 0
    assert a["groups"]["other"]["cpu"] == 1
    assert a["lengths"] == {"0": 1, "1": 4, "2": 3}
    assert a["disagree"] == 2 and a["empty"] == 1
    assert out["runs"]["A1"]["cpu"] == 2
    comparison = out["vs"]["A"]
    assert comparison["by_question"] == {"X": 1, "Y": 1}
    assert comparison["development"]["gain_cases"] == ["X-r1"]
    assert comparison["other"]["gain_cases"] == ["Y-r1"]
    assert comparison["exact"]["net"] == 2


@pytest.mark.parametrize("arm", ["A", "C"])
def test_two_improved_questions_required_per_comparator(study, arm):
    final = study[0]
    final["X-r2"]["D2"] = ["db"]
    other = "C" if arm == "A" else "A"
    final["X-r2"][other + "2"] = ["db"]
    out = evaluate(*study)
    comparison = out["vs"][arm]
    assert comparison["net"] == 1 and comparison["improved"] == ["Y"]
    assert comparison["by_question"]["X"] == 0
    assert out["vs"][other]["passed"] and not out["advance"]


def test_stable_extra_is_a_veto_even_if_present_in_one_base_run(study):
    final = study[0]
    final["Z-r1"]["D1"].append("extra")
    out = evaluate(*study)
    assert out["advance"]
    assert out["vs"]["A"]["run_extra"]["1"] == [["Z-r1", "extra"]]
    assert not out["vs"]["A"]["added_extra"]
    final["Z-r1"]["A1"].append("extra")
    final["Z-r1"]["D2"].append("extra")
    out = evaluate(*study)
    assert not out["advance"]
    assert not out["vs"]["A"]["run_extra"]["1"]
    assert out["vs"]["A"]["added_extra"] == [["Z-r1", "extra"]]


@pytest.mark.parametrize(("key", "lost"), [("Z-r1", "mail"), ("X-r1", "db")])
def test_other_true_services_including_primary_cannot_be_lost(study, key, lost):
    study[0][key]["D1"].remove(lost)
    out = evaluate(*study)
    assert out["vs"]["A"]["net"] == 2
    assert out["vs"]["C"]["lost_other"] == [[key, lost]]
    assert not out["advance"]


def test_all_report_exact_regression_vetoes_even_without_stable_extras(study):
    final = study[0]
    for key in ("X-r2", "Y-r1", "Z-r1"):
        final[key]["D1"].append("other")
    out = evaluate(*study)
    a = out["vs"]["A"]
    assert a["net"] == 2 and a["exact"]["net"] == -1
    assert not a["added_extra"] and not a["lost_other"] and not out["advance"]


@pytest.mark.parametrize("arm", ["A1", "B2", "C2", "D1"])
def test_invalid_anywhere_blocks_and_cannot_create_paired_gain(study, arm):
    study[0]["X-r1"][arm] = None
    out = evaluate(*study)
    assert not out["complete"] and not out["advance"]
    assert out["arms"][arm[0]]["invalid_cases"] == ["X-r1"]
    for ref, results in out["vs"].items():
        if arm[0] in (ref, "D"):
            assert results["unpaired"] == ["X-r1"]
            assert "X-r1" not in results["gain_cases"] + results["loss_cases"]


def test_invalid_groups_and_fields_cannot_shift_denominators(study):
    final, truth, targets, dev = study
    with pytest.raises(ValueError):
        evaluate(final, truth, targets, ["Z-r1"])
    with pytest.raises(ValueError):
        evaluate(final, truth, targets, dev + dev)
    final["X-r1"].pop("D1")
    with pytest.raises(ValueError):
        evaluate(*study)
