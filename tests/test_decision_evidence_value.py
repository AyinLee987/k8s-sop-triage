"""Distinct review targets and within-question controls, before any model is called."""

from copy import deepcopy
from itertools import product

import pytest

from scripts import decision_evidence_value as study


def _fixture(*groups):
    rows, labels = {}, {}
    for q, group in enumerate(groups):
        for n, types in enumerate(group, 1):
            key = f"FL{q:02}-r{n}.json"
            flags = {name: i in types for i, name in enumerate(study._BASE + study._BUSINESS)}
            rows[key] = {"total_tokens": n, "turns": n + 1, "flags": flags, "other_context": "context" in types}
            labels[key] = {"passed": "failed" not in types}
    return rows, labels


def test_fixed_selections_and_repeat_slots_without_receipt_multiplication():
    rows, labels = _fixture(
        [[0, "failed", 7], [1, "failed"], [5, 6, "failed"]],
        [[0], [2, 3, 4], ["failed"]],
        [["context"], [], []],
    )
    before = deepcopy((rows, labels))
    result = study.summarize(rows, labels)
    assert before == (rows, labels)
    groups = result["counts"]
    assert groups["default"] == {"runs": 3, "questions": 2, "failed": 2, "passed": 1}
    assert groups["business"] == {"runs": 3, "questions": 2, "failed": 2, "passed": 1}
    assert groups["added"] == {"runs": 2, "questions": 2, "failed": 1, "passed": 1}
    assert groups["combined"] == {"runs": 5, "questions": 2, "failed": 3, "passed": 2}
    assert groups["context_only"]["runs"] == 1
    assert result["categories"] == 9 and result["decisions"] == 27
    assert [result["by_categories"][str(i)]["runs"] for i in range(4)] == [4, 2, 2, 1]
    assert result["profiles"]["probe_check"]["outside_default"]["runs"] == 0
    assert result["profiles"]["catalog_check"]["only_signal"]["runs"] == 0
    assert result["fixed_default_additions"] == {
        "plans": 2,
        "by_failures": {"1": 1, "2": 1},
        "within_tokens": 1,
        "at_least": 2,
        "both": 1,
    }
    assert "FL0" not in repr(result) and "total_tokens" not in repr(result)


@pytest.mark.parametrize("group", list(product([[], [0], [1, 7], [5], [6, 5], ["failed", 5]], repeat=3)))
def test_all_selectors_operate_on_sets_and_never_use_a_grade_to_choose(group):
    rows, labels = _fixture(group)
    result = study.summarize(rows, labels)
    reverse = {k: {"passed": not v["passed"]} for k, v in labels.items()}
    flipped = study.summarize(dict(reversed(list(rows.items()))), reverse)
    for name, bucket in result["counts"].items():
        changed = flipped["counts"][name]
        assert changed["runs"] == bucket["runs"] and changed["failed"] == bucket["passed"]
    assert result["categories"] == sum(len(set(s) - {"failed"}) for s in group)
    assert result["counts"]["combined"]["runs"] == sum(bool(set(s) - {"failed"}) for s in group)
    assert result["counts"]["added"]["runs"] == sum(5 in s for s in group)
    assert result["fixed_default_additions"]["plans"] == flipped["fixed_default_additions"]["plans"]


@pytest.mark.parametrize(
    "fault",
    [
        "missing_grade",
        "integer_grade",
        "fourth",
        "wrong_question",
        "missing_repeat",
        "boolean_cost",
        "negative_cost",
        "turns",
        "missing_flag",
        "extra_flag",
        "numeric_flag",
        "context",
        "out_of_bounds",
    ],
)
def test_incomplete_choices_do_not_become_silent_controls(fault):
    rows, labels = _fixture(*[[[], [], []] for _ in range(9 if fault == "out_of_bounds" else 1)])
    name = next(iter(rows))
    row = rows[name]
    if fault == "missing_grade":
        labels.pop(name)
    if fault == "integer_grade":
        labels[name]["passed"] = 1
    if fault in ("fourth", "wrong_question"):
        other = "FL00-r4.json" if fault == "fourth" else "other-r1.json"
        rows[other], labels[other] = rows.pop(name), labels.pop(name)
    if fault == "missing_repeat":
        del rows[name], labels[name]
    if fault == "boolean_cost":
        row["total_tokens"] = False
    if fault == "negative_cost":
        row["total_tokens"] = -1
    if fault == "turns":
        row["turns"] = 0
    if fault == "missing_flag":
        del row["flags"]["answer"]
    if fault == "extra_flag":
        row["flags"]["raw"] = False
    if fault == "numeric_flag":
        row["flags"]["checkout_check"] = 1
    if fault == "context":
        row["other_context"] = None
    with pytest.raises(ValueError):
        study.summarize(rows, labels)
