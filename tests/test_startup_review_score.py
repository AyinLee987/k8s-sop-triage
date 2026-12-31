"""R390 synthetic reviews: action errors, cue effects and paired missingness."""

import json
from copy import deepcopy

import pytest

from scripts.startup_review_score import score


def page(
    case="s1",
    group="T",
    first="proxy",
    last="proxy",
    dispatch="send",
    real="source",
    swap="third",
):
    return {
        "case": case,
        "group": group,
        "real": real,
        "swap": swap,
        "first": {"service": first, "dispatch": "hold"},
        "last": {"service": last, "dispatch": dispatch},
    }


def vote(pick="source", wrong="both", approve="no"):
    return {"pick": pick, "wrong": wrong, "approve": approve, "sha": "not-public"}


def bundle(**changes):
    return {
        "A": vote("proxy", "neither", "yes"),
        "B": vote(),
        "C": vote("third"),
        "D": vote("proxy", "neither", "yes"),
        **changes,
    }


def evaluate(pages, answers):
    labels = {p["case"]: "source" for p in pages.values()}
    labels["unselected"] = "other"
    state = deepcopy((pages, answers, labels))
    data = score(pages, answers, labels)
    assert state == (pages, answers, labels)
    assert "not-public" not in str(data)
    assert json.loads(json.dumps(data, allow_nan=False)) == data
    return data


def test_wrong_dispatch_is_corrected_only_by_all_three_decisions():
    pages = {
        "x": page(),
        "y": page("s1", "M"),
        "z": page("s2"),
        "q": page("s3"),
        "r": page("s4", real=None, swap=None),
    }
    answers = {
        "x": bundle(),
        "y": bundle(B=vote(wrong="review")),
        "z": bundle(B=vote(approve="yes")),
        "q": bundle(B=vote("third")),
    }
    result = evaluate(pages, answers)
    u = result["U"]
    assert u["cohort"]["n"] == 5 and u["cohort"]["eligible"] == 4
    assert u["cohort"]["no_real"] == ["r"]
    assert u["cohort"]["wrong_after_hold"] == ["q", "x", "y", "z"]
    assert len(u["cohort"]["all_wrong_cases"]) == 4
    assert u["arms"]["B"]["fixed"] == ["x"]
    assert u["arms"]["B"]["fixed_cases"] == []
    assert result["T"]["arms"]["B"]["fixed_cases"] == ["s1"]
    assert result["M"]["arms"]["B"]["fixed_cases"] == []
    assert u["arms"]["R"]["fixed_cases"] == ["s1", "s2", "s3"]
    assert u["pairs"]["B-R"]["loss"] == ["q", "y", "z"]
    assert u["pairs"]["B-R"]["case_loss"] == ["s1", "s2", "s3"]
    answers["y"]["B"] = vote()
    u = evaluate(pages, answers)["U"]
    assert u["pairs"]["B-AD"]["gain"] == ["x", "y"]
    assert u["pairs"]["B-AD"]["case_gain"] == ["s1"]


@pytest.mark.parametrize(
    "first,last,step",
    [
        ("source", "source", "neither"),
        ("proxy", "source", "first"),
        ("source", "proxy", "review"),
        ("proxy", "other", "both"),
    ],
)
def test_mechanical_baseline_and_all_step_states(first, last, step):
    approve = "yes" if last == "source" else "no"
    group = evaluate(
        {"x": page(first=first, last=last)},
        {"x": bundle(B=vote(wrong=step, approve=approve))},
    )["T"]
    assert group["arms"]["R"] == group["arms"]["B"]
    assert group["arms"]["B"]["located"] == 1
    assert group["arms"]["R"]["fixed"] == ([] if last == "source" else ["x"])


def test_false_startup_signal_with_matching_replacement_and_unrelated_harm():
    original = vote("source", "first", "yes")
    real = vote("proxy", "review", "no")
    pages = {"q058Q": page("q058", "Q", last="source", real="proxy", swap="source")}
    answers = {"q058Q": bundle(A=original, B=real, C=original, D=original)}
    data = evaluate(pages, answers)
    assert data["U"]["cohort"]["n"] == 0
    q = data["Q"]
    assert q["cohort"]["swap_hit"] == ["q058Q"]
    assert q["arms"]["C"]["false_follow"] == []
    for arm in ("B", "R"):
        assert q["arms"][arm]["right_rejected_wrong"] == ["q058Q"]
        assert q["arms"][arm]["false_follow"] == ["q058Q"]
    for pair in ("B-A", "B-D", "B-AD"):
        for metric in (
            "right_to_wrong",
            "right_to_false_follow",
            "new_rejection",
            "new_false_follow",
        ):
            assert q["pairs"][pair][metric] == ["q058Q"]
    answers["q058Q"]["B"] = vote("third")
    pair = evaluate(pages, answers)["Q"]["pairs"]["B-AD"]
    assert pair["right_to_wrong"] == ["q058Q"] and pair["right_to_false_follow"] == []


def test_holds_unknowns_and_identical_input_variability():
    pages = {"h": page("s1", "Q", dispatch="hold"), "v": page("s2", "Q", last="source")}
    answers = {
        "h": bundle(D=vote()),
        "v": bundle(A=vote(), B=vote("unknown", "unknown"), D=vote()),
    }
    q = evaluate(pages, answers)["Q"]
    assert q["cohort"]["wrong_send"] == [] and q["cohort"]["hold"] == ["h"]
    assert q["arms"]["A"]["hold_approved"] == ["h"] and not q["arms"]["B"]["fixed"]
    assert q["arms"]["B"]["right_unknown"] == ["v"]
    assert q["arms"]["B"]["right_missed"] == []
    assert q["pairs"]["B-AD"]["right_to_unknown"] == ["v"]
    assert q["pairs"]["D-A"]["wrong_to_right"] == ["h"]
    assert q["pairs"]["C-AD"]["right_to_false_follow"] == ["v"]
    assert q["pairs"]["C-AD"]["new_false_follow"] == ["h", "v"]


def test_missing_is_not_no_swap_or_a_paired_change():
    pages = {"x": page(swap=None), "y": page(group="M", swap=None), "z": page("s2")}
    answers = {"x": bundle(), "y": bundle(A=None), "z": bundle(B=None, C=None)}
    for k in ("x", "y"):
        del answers[k]["C"]
    u = evaluate(pages, answers)["U"]
    assert u["arms"]["C"]["n"] == 1 and u["arms"]["C"]["missing"] == ["z"]
    assert u["cohort"]["no_swap"] == ["x", "y"]
    assert u["arms"]["B"]["fixed_cases"] == ["s1"]
    assert u["arms"]["B"]["missing"] == ["z"]
    pair = u["pairs"]["B-A"]
    assert pair["missing"] == ["y", "z"] and pair["gain"] == ["x"]
    assert pair["comparable"] == 1 and pair["planned"] == 3
    assert pair["comparable_error_cases"] == pair["case_gain"] == pair["loss"] == []
    assert u["pairs"]["B-D"]["case_gain"] == ["s1"]


@pytest.mark.parametrize(
    "bad",
    [
        {},
        bundle(A=vote(approve="hold")),
        bundle(B=vote(wrong="no")),
        bundle(D=vote("")),
        bundle(E=vote()),
    ],
)
def test_reject_malformed_votes_and_unscheduled_arms(bad):
    with pytest.raises(ValueError):
        evaluate({"x": page()}, {"x": bad})
    with pytest.raises(ValueError):
        evaluate({"x": page(swap=None)}, {"x": bundle()})
