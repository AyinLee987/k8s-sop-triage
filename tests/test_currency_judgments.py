"""Reference evidence is distinct from a verdict on the whole incident."""

from copy import deepcopy

import pytest
from test_currency_draft import bound

from scripts import currency_judgments as cj
from triage.currency_card import card


@pytest.fixture
def source():
    return card(bound())


def reference():
    return [
        ["S", ["F3", "F4"]],
        ["R", ["F3", "M4"]],
        ["R", ["F2", "F3"]],
        ["U", ["M1", "M2"]],
        ["S", ["M1", "M2"]],
        ["S", ["C1", "C2"]],
        ["U", ["F4", "M4"]],
        ["R", ["M6"]],
        ["U", ["M1", "M2"]],
        ["U", ["F3", "M6"]],
    ]


def test_only_difference_is_review_reminder(source):
    first = cj.question(source)
    extra = cj.question(source, hint=True)
    assert extra.pop("hint") == cj.HINT
    assert first == extra and set(first) == {"events", "unit", "scope", "statements", "rules"}
    assert len(first["statements"]) == 10
    assert "218.000" in first["statements"][0]
    assert "未指明" in first["statements"][3]
    assert "213" in first["statements"][1]
    assert "216.000" in first["statements"][5]


def test_scope_and_anchors_are_separate(source):
    task = cj.question(source)
    answers = reference()
    initial = deepcopy(answers)
    r = cj.evaluate(task, answers)
    assert answers == initial and r["categories"] == r["with_anchors"] == 10
    assert r["report_correct"] == 2 and r["changed_valid"] == 0
    answers[3][0] = "R"
    answers[4][0] = "U"
    answers[7][1] = ["M1"]
    result = cj.evaluate(task, answers)
    assert result["report_correct"] == 1 and result["changed_valid"] == 1
    assert result["categories"] == 8 and result["with_anchors"] == 7


@pytest.mark.parametrize("field", ["shared_rpc_id", "clock_offsets_known"])
def test_changed_cross_clock_assumptions(source, field):
    source["scope"][field] = True
    with pytest.raises(ValueError):
        cj.question(source)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        False,
        [],
        {"result": True},
        ["S", []],
        ["S", ["F3"] * 2],
        ["S", ["C3"]],
        ["S", ["M1", "M2", "M3", "M4", "M5"]],
        ["R", ["F1"], "reason"],
        ["?", ["M2"]],
    ],
)
def test_malformed_answer_is_not_an_abstention(source, bad):
    answers = reference()
    answers[3] = bad
    with pytest.raises(ValueError):
        cj.evaluate(cj.question(source), answers)
    with pytest.raises(ValueError):
        cj.evaluate(cj.question(source), answers[:2])
