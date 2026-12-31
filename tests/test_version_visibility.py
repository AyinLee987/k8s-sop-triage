"""Synthetic R346 registration cut, row identity and safety checks."""

import json
from copy import deepcopy

import pytest

from scripts.version_visibility import evaluate


def sample():
    doc = {
        "rs": [
            [
                [1, 4, 5],
                "cart",
                7,
                {"copies": 0, "limit": 200, "rev": 4, "basis": "server"},
            ],
            [
                [1, 4, 5],
                "cart",
                9,
                {"copies": 1, "limit": 50, "rev": 5, "basis": "server"},
            ],
        ],
        "readings": [[[2, 8, 9], "cart", 9, 1, 20, 300]],
    }
    # Deliberately swap numeric IDs between the original and shared views.
    view = {"cut": 8, "rs": [[1, 1, 9], [2, 2, 7]], "readings": [[0, 0, 7]]}
    return doc, view


def one(doc, view):
    return evaluate({"q": doc}, {"q": view}, {"q": "cart"}, {"q": []})


def detail(result, stage="early"):
    return result[stage]["details"]["q"]["services"]["cart"]


def test_complete_names_detached_at_inclusive_cut_and_repaired():
    doc, view = sample()
    saved = deepcopy((doc, view))
    result = one(doc, view)
    assert (doc, view) == saved and result == json.loads(json.dumps(result))
    x = detail(result)
    assert x["original"] and x["shared"] and x["disconnected"] and x["recovered"]
    assert not x["clean"] and not x["excerpt"] and not x["incomplete"]
    assert result["early"]["rows"]["readings"]["excerpt"] == 1
    assert result["early"]["target"]["recovered"] == 1
    assert result["recovered_questions"] == ["q"] and not result["advance"]
    assert "server" not in json.dumps(result)


@pytest.mark.parametrize(
    "part,reason", [("rs", "missing_rs"), ("readings", "missing_metric")]
)
def test_incomplete_record_cannot_count_as_name_repair(part, reason):
    doc, view = sample()
    view["readings"][0][0] = 2
    view[part][0][1] = None
    x = detail(one(doc, view))
    assert x["clean"] and x["shared"] and not x["excerpt"]
    assert x["incomplete"] and not x["recovered"]
    assert x["reason"]["excerpt"] == reason


def test_earlier_matching_pod_already_supplies_the_link():
    doc, view = sample()
    doc["readings"].append([[3, 6, 7], "cart", 9, 4, 12, 600])
    view["readings"].append([2, 2, 7])
    x = detail(one(doc, view))
    assert x["excerpt"] and not x["recovered"]
    view["readings"][1] = [0, 0, None]
    view["readings"][0][1] = None
    x = detail(one(doc, view))
    assert x["disconnected"] and x["shared"] and not x["recovered"]


def test_drop_fields_can_merge_across_rows_but_not_across_time():
    doc, view = sample()
    doc["rs"][1][3]["copies"] = None
    doc["rs"].append([[3, 9, 10], "cart", 9, {"copies": 1}])
    view["rs"].append([2, 2, 7])
    result = one(doc, view)
    assert not detail(result)["original"] and detail(result)["state"] == "no_count"
    assert detail(result, "full")["recovered"]
    assert result["early"]["rows"]["rs"]["original"] == 2
    assert not result["recovered"]


@pytest.mark.parametrize("old", [7, None, 3])
def test_old_unknown_or_unrelated_pod_cannot_validate_a_shared_alias(old):
    doc, view = sample()
    doc["readings"].append([[3, 8, 9], "cart", old, 3, 20, 300])
    view["readings"].append([1, 1, 7])
    x = detail(one(doc, view))
    assert x["original"] and not x["shared"]
    assert x["new_mismatch"] and not x["recovered"]
    doc["readings"][0][3] = 0
    assert not detail(one(doc, view))["original"]


@pytest.mark.parametrize("version", [9, 12, None])
def test_hidden_conflict_third_version_or_missing_id_cannot_create_credit(version):
    doc, view = sample()
    doc["rs"].append([[4, 7, 8], "cart", version, {"copies": 2}])
    view["rs"].append([None, None, None])
    x = detail(one(doc, view))
    assert not x["original"] and not x["shared"] and x["new_mismatch"]


def test_approval_requires_distinct_omissions_and_no_full_stage_harm():
    ids = ("P-r1", "P-r2", "Q-r1", "R-r1")
    inputs, records = {}, {}
    for name in ids:
        inputs[name], records[name] = sample()
    targets = dict.fromkeys(ids, "cart")
    initial = {"P-r1": [], "P-r2": ["other"], "Q-r1": ["cart"], "R-r1": None}
    result = evaluate(inputs, records, targets, initial)
    assert result["recovered_questions"] == ["P"] and not result["advance"]
    initial["Q-r1"] = []
    assert evaluate(inputs, records, targets, initial)["advance"]
    targets["R-r1"] = None
    inputs["R-r1"]["readings"][0][0] = [4, 10, 11]
    records["R-r1"]["readings"][0] = [2, 2, 0]
    result = evaluate(inputs, records, targets, initial)
    assert result["full"]["other"]["lost"] == 1 and not result["advance"]
    records["R-r1"]["readings"][0] = [0, 0, 7]
    inputs["R-r1"]["readings"][0][2] = 7
    result = evaluate(inputs, records, targets, initial)
    assert result["full"]["other"]["new_mismatch"] == 1 and not result["advance"]


def test_invalid_alignment_and_codes_are_rejected():
    doc, view = sample()
    view["rs"][1][0] = True
    with pytest.raises(ValueError):
        one(doc, view)
    view["rs"].pop()
    with pytest.raises(ValueError):
        one(doc, view)
