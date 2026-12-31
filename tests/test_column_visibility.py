"""R347. Synthetic version rows and visibility flags in A B C D E a b order."""

import json
from copy import deepcopy

import pytest

from scripts.column_visibility import evaluate


def sample():
    doc = {
        "rs": [
            [
                [1, 3, 4],
                "api",
                43,
                {"copies": 0, "limit": 200, "basis": "server", "rev": 5},
            ],
            [
                [1, 3, 4],
                "api",
                69,
                {"copies": 1, "limit": 50, "basis": "server", "rev": 6},
            ],
        ],
        "readings": [[[2, 8, 9], "api", 69, 20, 50, 120]],
    }
    view = {
        "cut": 8,
        "rs": [[11, 33, 11, 69, 33, 11, 33], [None, None, 12, 43, None, 12, None]],
        "readings": [[0, 42, 0, 43, 42, 0, 42]],
    }
    return doc, view


def one(doc, view):
    return evaluate({"x": doc}, {"x": view}, {"x": "api"}, {"x": []})["early"]


def test_drop_and_positive_pair_are_separate_and_alias_values_do_not_matter():
    doc, view = sample()
    saved = deepcopy((doc, view))
    layer = one(doc, view)
    assert saved == (doc, view) and json.loads(json.dumps(layer)) == layer
    assert layer["target"]["drop"] == {
        "original": 1,
        "A": 0,
        "B": 0,
        "C": 1,
        "D": 1,
        "E": 0,
        "a": 1,
        "b": 0,
    }
    assert layer["rows"]["readings"]["C"] == 1
    assert layer["target"]["paired"] == {
        "original": 1,
        "A": 0,
        "B": 0,
        "C": 0,
        "D": 1,
        "E": 0,
        "a": 0,
        "b": 0,
    }
    assert layer["omitted"]["recovered"] == 1
    assert layer["details"]["x"]["services"]["api"]["reason"]["C"] == "disconnected"
    doc["readings"][0][3] = 0
    info = one(doc, view)["target"]
    assert info["drop"]["D"] == 1 and not any(info["paired"].values())
    assert not info["recovered"]


@pytest.mark.parametrize("col", [4, 6])
def test_whitespace_or_optimistic_bound_can_explain_the_recovery(col):
    doc, view = sample()
    view["rs"][1][col] = 42
    result = one(doc, view)["all"]
    assert result["paired"]["D"] and not result["recovered"]


@pytest.mark.parametrize("identity", [None, 71, 69])
def test_omitted_unknown_third_or_contradictory_version_cannot_earn_credit(identity):
    doc, view = sample()
    doc["rs"].append([[5, 6, 7], "api", identity, {"copies": 2}])
    view["rs"].append([None] * 7)
    group = one(doc, view)["all"]
    assert not any(group["drop"].values()) and not any(group["paired"].values())
    assert group["mismatch"]["D"] == 1


def test_alias_collision_and_invalid_observation_link_fail_conservatively():
    doc, view = sample()
    view["rs"][0][3] = 43
    assert not one(doc, view)["all"]["drop"]["D"]
    view["rs"][0][3] = 69
    doc["readings"].append([[3, 4, 5], "api", 43, 10, 100, 300])
    view["readings"].append([None, None, None, 43, None, None, None])
    group = one(doc, view)["all"]
    assert group["drop"]["D"] and group["mismatch"]["D"]
    assert not group["paired"]["D"] and not group["recovered"]


def test_all_visible_rows_are_merged_at_the_cut():
    doc, view = sample()
    doc["rs"][1][3]["copies"] = None
    doc["rs"].append([[3, 9, 10], "api", 69, {"copies": 1}])
    view["rs"].append([None, None, 12, 43, None, 12, None])
    assert not one(doc, view)["target"]["drop"]["D"]
    view["cut"] = 9
    assert one(doc, view)["target"]["paired"]["D"] == 1
    view["rs"][2][3] = None
    assert not one(doc, view)["target"]["drop"]["D"]


@pytest.mark.parametrize("col", [0, 1, 2, 4])
def test_any_real_baseline_loss_at_either_cut_vetoes_advance(col):
    docs, records = {}, {}
    for k in ("x-r1", "x-r2", "y-r1", "z-r1"):
        docs[k], records[k] = sample()
    targets = dict.fromkeys(docs, "api")
    initial = {"x-r1": [], "x-r2": [], "y-r1": ["api"], "z-r1": None}
    result = evaluate(docs, records, targets, initial)
    assert not result["advance"] and result["recovered_questions"] == ["x"]
    initial["y-r1"] = ["other"]
    assert evaluate(docs, records, targets, initial)["advance"]
    targets["z-r1"] = None
    view = records["z-r1"]
    docs["z-r1"]["readings"][0][0][1] = 10
    view["rs"][1][col] = view["readings"][0][col] = 88
    view["readings"][0][3] = None
    result = evaluate(docs, records, targets, initial)
    assert result["early"]["other"]["lost"] == 0
    assert result["full"]["other"]["lost"] == 1 and not result["advance"]
    docs["z-r1"]["readings"][0][2] = 43
    view["readings"][0][3] = 43
    result = evaluate(docs, records, targets, initial)
    assert result["full"]["all"]["mismatch"]["D"] == 1 and not result["advance"]


def test_reject_bad_alignment_and_noninteger_token():
    doc, view = sample()
    view["rs"][1][6] = True
    with pytest.raises(ValueError):
        one(doc, view)
    view["rs"][1].pop()
    with pytest.raises(ValueError):
        one(doc, view)
