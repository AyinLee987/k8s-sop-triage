"""Synthetic R342 cases with balanced question orders."""

import json
from copy import deepcopy

import pytest

from scripts.focus_gate import evaluate


@pytest.fixture
def cohort():
    cases, answers, order = {}, {}, {}
    for i in range(30):
        key = f"example{i:02}"
        cases[key] = {"target": "mail", "first": "mail", "final": "mail", "send": True}
        order[key] = "inspect" if i < 15 else "cause"
        answer = {"pick": "mail", "wrong": "neither", "approve": "yes", "sha": "dummy"}
        answers[key] = {
            "I": dict(answer),
            "C": dict(answer),
            "D": dict(answer, inspect="mail"),
        }
    for key in ("example00", "example15"):
        answers[key]["C"].update(pick="front", wrong="both")
        answers[key]["D"]["inspect"] = "front"
    return cases, answers, order


def test_improvement_requires_explicit_separation_and_order_balance(cohort):
    saved = deepcopy(cohort)
    result = evaluate(*cohort)
    assert cohort == saved and result == json.loads(json.dumps(result))
    assert result["passed"] and all(result["gate"].values())
    for field in ("pick", "wrong"):
        assert result["all"][field] == {
            "C": 28,
            "D": 30,
            "gain": 2,
            "loss": 0,
            "net": 2,
            "gain_cases": ["example00", "example15"],
            "loss_cases": [],
        }
        assert result["cause"][field]["gain_cases"] == ["example15"]
        assert result["inspect"][field]["gain_cases"] == ["example00"]
    assert result["all"]["separated"] == ["example00", "example15"]
    cohort[2]["example15"] = "inspect"
    assert not evaluate(*cohort)["gate"]["balanced"]


@pytest.mark.parametrize(
    "field,bad", [("inspect", "unknown"), ("pick", "unknown"), ("pick", "cart")]
)
def test_unknown_or_incorrect_choice_never_counts_as_separation(cohort, field, bad):
    cohort[1]["example00"]["D"][field] = bad
    result = evaluate(*cohort)
    assert result["all"]["separated"] == ["example15"]
    assert result["gate"]["complete"] and not result["passed"]


@pytest.mark.parametrize("field,bad", [("pick", "unknown"), ("wrong", "unknown")])
def test_aggregate_gain_cannot_hide_order_loss(cohort, field, bad):
    _, answers, _ = cohort
    answers["example01"]["C"][field] = answers["example02"]["C"][field] = bad
    answers["example16"]["D"][field] = answers["example17"]["D"][field] = bad
    result = evaluate(*cohort)
    assert result["all"][field]["net"] == 2
    assert result["cause"][field]["net"] == -1
    assert not result["gate"][field + "_stable"] and not result["passed"]


def test_wrong_field_compared_to_labels_independently_of_pick(cohort):
    cases, answers, _ = cohort
    for i, (first, last, truth) in enumerate(
        [
            ("front", "mail", "first"),
            ("mail", "front", "review"),
            ("cart", "front", "both"),
            ("mail", "mail", "neither"),
        ],
        start=1,
    ):
        k = f"example{i:02}"
        cases[k].update(first=first, final=last)
        answers[k]["C"]["wrong"] = "unknown"
        answers[k]["D"].update(pick="unknown", wrong=truth)
    full = evaluate(*cohort)["all"]
    assert full["wrong"]["gain"] == 6 and full["wrong"]["D"] == 30
    assert full["derived"]["D"] == 26
    assert full["pick"]["loss"] == 4


def test_no_offset_of_new_risks_and_holds_are_excluded(cohort):
    cases, answers, _ = cohort
    for key in ("example01", "example02", "example03"):
        cases[key]["final"] = "cart"
    cases["example02"]["send"] = cases["example06"]["send"] = False
    for key in ("example01", "example02", "example05"):
        answers[key]["C"]["approve"] = "no"
    for key in ("example03", "example04", "example06"):
        answers[key]["D"]["approve"] = "no"
    result = evaluate(*cohort)
    assert result["all"]["missed"] == ["example01"]
    assert result["all"]["new_block"] == ["example04"]
    assert not result["gate"]["no_missed"] and not result["gate"]["no_new_block"]
    assert not result["passed"]


@pytest.mark.parametrize("arm", ["I", "C", "D"])
def test_any_missing_answer_fails_gate_without_imputing_an_action(cohort, arm):
    cases, answers, _ = cohort
    cases["example01"]["final"] = "cart"
    answers["example01"]["C"]["approve"] = "no"
    answers["example01"][arm] = None
    result = evaluate(*cohort)
    assert result["all"]["missing"] == ["example01"]
    assert not result["passed"] and not result["gate"]["complete"]
    if arm != "I":
        assert result["all"]["paired"] == 29
        assert not result["all"]["missed"]
        assert not result["all"]["wrong"]["loss_cases"]


def test_rejects_unpaired_or_unknown_order(cohort):
    cases, answers, order = cohort
    with pytest.raises(ValueError):
        evaluate(cases, answers, {})
    order["example00"] = "other"
    with pytest.raises(ValueError):
        evaluate(*cohort)
