"""Only invented tickets and services are used here."""

import json

import pytest

from scripts.cue_timing_score import score


def page(first="x", last="x", cue="y", dispatch="send"):
    return {
        "first": {"service": first, "dispatch": "hold"},
        "last": {"service": last, "dispatch": dispatch},
        "cue": cue,
        "conflict": cue != last,
    }


def mark(pick="x", wrong="neither", approve="yes"):
    return {"pick": pick, "wrong": wrong, "approve": approve, "sha": "unused"}


def fixture():
    pages = {
        "a": page(),
        "b": page(first="y", cue="x"),
        "c": page(first="y", last="z", dispatch="hold"),
        "d": page(),
    }
    labels = {k: "x" for k in (*pages, "outside")}
    base = {
        "a": mark(),
        "b": mark(wrong="first"),
        "c": mark("x", "both", "no"),
        "d": mark(),
    }
    answers = {
        k: {
            a + i: base[k]
            for a in "ABCD"
            for i in "12"
            if a in "CD" or i == "1" or p["conflict"]
        }
        for k, p in pages.items()
    }
    return pages, answers, labels


def test_cohorts_schedule_and_mechanical_cue():
    obj = score(*fixture())
    assert "unused" not in json.dumps(obj)
    assert obj["keep"] == ["a", "b", "d"]
    assert obj["groups"]["right_conflict"] == ["a", "d"]
    assert obj["groups"]["first_wrong"] == ["b"]
    assert obj["cue"]["perfect"] == ["b"]
    assert obj["cue"]["follow_false"] == ["a", "c", "d"]
    assert obj["runs"]["A1"]["n"] == 4
    assert obj["runs"]["A2"]["n"] == 3
    assert obj["both"]["A"]["missing"] == []
    assert obj["both"]["D"]["first_located"] == ["b"]
    assert obj["pairs"]["BC"]["valid"] == 3
    assert obj["pairs"]["CD"]["valid"] == 4


def test_hold_is_not_a_wrong_send():
    p, a, t = fixture()
    a["c"]["D2"] = mark("x", "both", "yes")
    obj = score(p, a, t)
    assert obj["both"]["C"]["held"] == ["c"]
    assert obj["both"]["C"]["wrong_last_rejected"] == ["c"]
    assert obj["both"]["C"]["right_rejected"] == []
    assert obj["runs"]["D2"]["hold_approved"] == ["c"]
    assert obj["both"]["D"]["held"] == []
    assert obj["pairs"]["CD"]["loss"] == ["c"]


def test_rejection_and_wrong_pick_are_different_from_step_error():
    p, a, t = fixture()
    for i in "12":
        a["a"]["C" + i] = mark("y", "both", "no")
        a["b"]["D" + i] = mark(wrong="neither")
    a["d"]["C1"] = mark(approve="no")
    obj = score(p, a, t)
    c, d = obj["both"]["C"], obj["both"]["D"]
    assert c["any_right_rejected"] == ["a", "d"]
    assert c["right_to_wrong"] == c["wrong_pick_rejected"] == ["a"]
    assert d["right"] == d["right_conflict"] == ["a", "d"]
    assert d["first_located"] == d["any_right_rejected"] == []
    cd = obj["pairs"]["CD"]
    assert cd["rescue"] == cd["gain"] == ["a", "d"]
    assert cd["rescue_twice_rejected"] == ["a"]
    assert cd["loss"] == ["b"]


def test_unknown_refusal_and_incomplete_pairs():
    p, a, t = fixture()
    for i in "12":
        a["a"]["C" + i] = mark("y", "both")
        a["a"]["D" + i] = mark("unknown", "unknown", "no")
    a["b"]["D2"] = None
    a["c"]["C1"] = None
    a["d"]["D1"] = None
    a["d"]["D2"] = mark(approve="no")
    obj = score(p, a, t)
    cd = obj["pairs"]["CD"]
    assert cd["valid"] == 1 and cd["missing"] == ["b", "c", "d"]
    assert cd["loss"] == cd["gain"] == cd["new_wrong"] == []
    assert cd["wrong_to_refusal"] == ["a"]
    assert obj["both"]["D"]["unknown"] == ["a"]
    assert obj["both"]["D"]["any_right_rejected"] == ["a", "d"]
    assert obj["both"]["D"]["right_to_wrong"] == []


def test_missing_entire_run_and_invalid_schedule():
    p, a, t = fixture()
    for k in a:
        a[k]["C1"] = None
    obj = score(p, a, t)
    assert obj["both"]["C"]["located"] == []
    assert obj["pairs"]["CD"]["valid"] == 0
    with pytest.raises(ValueError):
        score(p, {**a, "b": {**a["b"], "A2": None}}, t)
    del a["a"]["C1"]
    with pytest.raises(ValueError):
        score(p, a, t)
