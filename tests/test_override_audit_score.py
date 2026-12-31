"""R399. Synthetic votes, with repeated reviews of the same incident."""

import json

import pytest

from scripts.override_audit_score import score


def mark(pick="x", wrong="both", approve="no"):
    return {"pick": pick, "wrong": wrong, "approve": approve, "sha": "private"}


def packet():
    pages = {
        k: {
            "case": k[:-1],
            "group": k[-1],
            "first": {"service": "z", "dispatch": "hold"},
            "last": {
                "service": "x" if k == "vT" else "y",
                "dispatch": "hold" if k == "qQ" else "send",
            },
            "real": "x",
            "swap": "z",
        }
        for k in ("uT", "uM", "wT", "vT", "qQ")
    }
    answers = {k: {"B": mark(), "C": mark("z", "review")} for k in pages}
    answers["vT"] = {"B": mark("x", "first", "yes"), "C": mark("x", "first", "yes")}
    answers["qQ"]["C"] = mark()
    answers["wT"]["C"] = mark("unknown", "unknown")
    actions = {
        k: {"B1": "keep", "B2": "keep", "C1": "repeat", "C2": "hide_start"}
        for k in pages
    }
    actions["uM"]["C2"] = "keep"
    return pages, {k: "x" for k in ("u", "w", "v", "q")}, answers, actions, {}


def test_unique_case_pass_requires_every_original_error():
    obj = score(*packet())
    assert "private" not in json.dumps(obj)
    m = obj["main"]
    assert m["n"] == 3 and m["n_cases"] == 2
    assert m["passed"] == ["uT", "wT"]
    assert m["passed_cases"] == ["w"]
    assert m["follow_false"]["leaked"] == ["uM"]
    assert m["unknown"]["stopped"] == ["wT"]
    assert m["kept_correction"] == ["uM", "uT", "wT"]
    assert m["C"]["mixed"] == ["uM"]
    assert m["C"]["step_unknown"] == ["wT"]
    assert m["stopped_incorrect"] == ["uT", "wT"]
    assert obj["groups"]["M"]["C"]["passed_wrong"] == ["uM"]


def test_holds_and_correct_service_do_not_enter_main():
    g = score(*packet())["groups"]
    assert g["all"]["B"]["n"] == 5
    assert g["all"]["C"]["disturbed"] == ["qQ", "vT"]
    assert g["Q"]["C"]["old_correct"] == ["qQ"]
    assert g["T"]["B"]["old_correct"] == ["uT", "vT", "wT"]
    assert g["all"]["C"]["on_incorrect"] == {
        "repeat": 3,
        "hide_start": 2,
        "keep": 1,
        "missing": 0,
    }
    assert g["all"]["C"]["on_correct"]["repeat"] == 2


def test_missing_is_neither_approval_nor_recheck():
    p, l, a, v, f = packet()
    v["uT"]["C1"] = None
    v["wT"]["B2"] = None
    v["uM"]["B1"] = "repeat"
    a["qQ"]["C"] = None
    out = score(p, l, a, v, f)
    m = out["main"]
    assert m["n"] == 3 and m["passed"] == m["passed_cases"] == []
    assert m["disturbed_correction"] == ["uM"]
    assert m["kept_correction"] == ["uT"]
    assert m["C"]["passed_wrong"] == ["uM"]
    assert m["follow_false"]["missing"] == ["uT"]
    assert out["groups"]["Q"]["C"]["old_missing"] == ["qQ"]
    assert not out["groups"]["Q"]["C"]["old_incorrect"]


def test_three_conditions_and_empty_error_group():
    p, l, a, v, f = packet()
    for page in p.values():
        page["last"]["dispatch"] = "hold"
    a["uT"]["B"] = mark("x", "both", "yes")
    a["wT"]["B"] = mark("x", "first", "no")
    out = score(p, l, a, v, f)
    assert out["main"]["n"] == out["main"]["n_passed_cases"] == 0
    assert out["groups"]["T"]["B"]["old_incorrect"] == ["uT", "wT"]


def test_unknown_action_rejected():
    p, l, a, v, f = packet()
    v["uT"]["C2"] = "hide_votes"
    with pytest.raises(ValueError):
        score(p, l, a, v, f)
