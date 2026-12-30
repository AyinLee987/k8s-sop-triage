"""Exact selection controls, including tied questions and harmful changes."""

import pytest

from scripts import priority_routing as q


def test_convolution_keeps_three_per_question_and_negative_scores():
    values = {"q1-r1": -1, "q1-r2": 0, "q1-r3": 1, "q2-r1": 1, "q2-r2": 0, "q2-r3": 0}
    result = q.conditional(values, {"q1-r3", "q2-r1"})
    assert result == {"total": 9, "expected": "1/3", "at_least": 1}
    assert q.conditional(values, set()) == {"total": 1, "expected": "0", "at_least": 1}
    with pytest.raises(ValueError):
        q.conditional({"r": 1}, {"r"})


def test_group_controls_change_the_reference_under_difficulty_shift():
    values = {f"q{n}-r{i}": int(n == 1) for i in (1, 2, 3) for n in (1, 2)}
    chosen = {"q1-r1", "q1-r3"}
    assert q.conditional(values, chosen) == {"total": 3, "expected": "2", "at_least": 3}
    assert q.unconditional(values, chosen) == {
        "total": 15,
        "expected": "1",
        "at_least": 3,
    }


def test_matched_denominators_and_no_automatic_credit_for_uncertain_edits():
    report = q.verified()
    assert all(r["unpassed"] + r["missed"] == 18 for r in report.values())
    assert all(
        r["unpassed"] + r["passed"] == len(r["selected"]) for r in report.values()
    )
    rare = report["repeated"]
    assert rare["matched"] == {"total": 243, "expected": "3", "at_least": 12}
    assert (
        rare["blind"]["with_pending"]
        == rare["verify"]["now"]
        == report["none"]["blind"]["old"]
    )
    assert rare["blind"]["unknown_removed"] == 1
    assert rare["blind"]["eligible"] == 3
    assert report["all"]["blind"]["true_removed"] == 1
