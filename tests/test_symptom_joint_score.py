"""No stable attribution from one grade alone, or from an absent counterfactual."""

import pytest

from scripts import symptom_joint_plot as plot
from scripts import symptom_joint_score as x


@pytest.mark.parametrize(
    "bits,expected",
    [
        ("01", "single_sufficient"),
        ("0011", "single_sufficient"),
        ("0111", "single_sufficient"),
        ("0001", "joint_only"),
        ("0000", "never"),
        ("0010", "joint_regression"),
        ("1110", "original_pass"),
        ("10", "original_pass"),
        ("0?01", "missing"),
    ],
)
def test_joint_interpretation(bits, expected):
    assert x.classify(bits) == expected


def verdict(good):
    return {
        "success": good,
        "strict": False,
        "causes": [["对", "对"]],
        "extra": int(not good),
    }


def test_conflict_even_if_each_grader_sees_a_single_fix():
    a = x.outcome([verdict(False), verdict(True), verdict(False), verdict(True)])
    b = x.outcome([verdict(False), verdict(False), verdict(True), verdict(True)])
    assert x.stability([a, b], "success") == "disagree"
    assert x.stability([a, b], "strict") == "never"
    c = x.outcome([None, verdict(False)])
    assert x.stability([c, c], "success") == "missing"


def test_target_change_not_visible_in_total_success():
    a = verdict(False)
    b = {**a, "causes": [["错", "-"]]}
    v = x.impact(a, b, 0)
    assert not v["same_grade"] and not v["target_same"] and not v["pass_change"]
    assert x.impact(a, None, 0) == "missing"
    assert x.outcome([verdict(True)] * 3 + [verdict(False)])["success"][
        "joint_breaks_single"
    ]


def test_public_results():
    out = x.check()
    assert plot.chart(out) == plot.FILE.read_text(encoding="utf-8")
    assert len(out["real"]) == 14 and len(out["reads"]) == 33
    assert sum(len(v[0]["extra"]) == 4 for v in out["reads"].values()) == 10
    assert sum(sum(v["success"].values()) for v in out["totals"].values()) == 33
    assert sum(all(v["target_same"] for v in vs) for vs in out["real"].values()) == 12
    assert set(out["conditional"]) == {"FL04-r2", "H22", "FV02-r3"}
    assert all(
        v["target_same"] and v["pass_change"] == -1
        for v in out["conditional"]["FV02-r3"]
    )
    assert out["losses"]["success"] == {
        "joint_breaks_single": ["FV02-r3"],
        "single_breaks_original": [("FV07-r1", 2), ("FV07-r2", 2)],
    }


def test_breaks_are_separate_from_primary_class():
    row = x.outcome([verdict(ok) for ok in [True, True, False, False]])
    assert row["success"]["type"] == "original_pass"
    assert x.losses({"a": [row, row]}, "success") == {
        "joint_breaks_single": ["a"],
        "single_breaks_original": [("a", 3)],
    }
