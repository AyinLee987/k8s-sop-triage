"""Stable improvements require independent complete reports and every corresponding grade."""

import pytest

from scripts import priority_review_score as s


def mark(*, passed=True):
    return {
        "success": passed,
        "strict": passed,
        "causes": [["对", "对"] if passed else ["没定", "-"]],
        "extra": 0,
    }


def test_two_kinds_of_disagreement_and_missing_data_are_separate():
    yes = mark()
    no = mark(passed=False)
    a = s.aggregate("FL03-r1", "A", [[yes, yes], [no, no]])
    b = s.aggregate("FL03-r1", "B", [[no, yes], [no, yes]])
    c = s.aggregate("FL03-r1", "B", [[yes, yes], [None, None]])
    assert a["success"] == b["success"] == "split"
    assert a["judge_disagreements"] == 0 and b["judge_disagreements"] == 2
    assert a["reports"] == ["yes", "no"] and b["reports"] == ["split", "split"]
    assert c["success"] == "missing" and c["missing"] == 2
    assert s.transitions({"slot": {"A": a, "B": c}}, "A", "B")["gain"] == []


def test_gains_are_counted_on_distinct_questions_and_keep_losses_visible():
    yes = mark()
    no = mark(passed=False)
    y = s.aggregate("FL03-r1", "A", [[yes, yes], [yes, yes]])
    n = s.aggregate("FL03-r1", "B", [[no, no], [no, no]])
    rows = {
        "FL03-r1": {"A": n, "B": y},
        "FL03-r2": {"A": n, "B": y},
        "FL03-r3": {"A": y, "B": n},
    }
    x = s.transitions(rows, "A", "B")
    assert x["questions"] == ["FL03"] and len(x["gain"]) == 2
    assert x["loss"] == ["FL03-r3"] and x["lost_causes"] == [["FL03-r3", 1]]
    assert len(x["strict_losses"]["mechanism"]) == 1


def test_v4_uncertain_mechanism_is_not_a_strict_pass():
    kept = {
        "success": True,
        "strict": False,
        "causes": [["对", "如实未定"]],
        "extra": 0,
    }
    x = s.aggregate("FL03-r2", "O", [[kept, kept]])
    assert x["success"] == "yes" and x["strict"] == "no"
    assert x["causes"][0] == {"position": "yes", "mechanism": "no", "credit": "yes"}


def test_evidence_citations_are_checked_individually():
    source = {"原稿": "xx xx", "查询记录": {"记录": {"L003": []}}}
    result = {
        "quote": "xx",
        "references": ["L003", "L004", "L003"],
        "report": "附表 L003",
    }
    a = s.citations(source, "A", result)
    b = s.citations(source, "B", result)
    assert b["found"] == 2 and a["found"] == 0 and b["duplicates"] == 1
    assert b["quote_repeated"] and b["code_in_answer"] and b["table_word_in_answer"]
    assert (
        s.checks(
            {"x": {"issue": "", "marks": {"refs": None, "quote": True}}}, {"x": b}
        )["found"]
        == 2
    )
    with pytest.raises(ValueError):
        s.checks({"x": {"issue": "", "marks": {"refs": [], "quote": True}}}, {"x": b})


def test_empty_missing_grid_does_not_manufacture_negative_grades():
    jobs = {
        str(j): list(z)
        for j, z in enumerate(
            (n, a, r) for n in s.roster() for a in s.trial.ARMS for r in (1, 2)
        )
    }
    judges = {
        str(j): list(z)
        for j, z in enumerate((n, "O", 1, r) for n in s.roster() for r in (1, 2))
    }
    missing = {"marks": None, "issue": "exit", "usage": None}
    x = s.score(
        {
            "flags": sorted(s.trial.routing.verified()["repeated"]["selected"]),
            "review_digest": s.trial.REVIEW,
            "rule": s.trial.GRADE_RULE,
            "reviews": dict.fromkeys(jobs, missing),
            "grades": dict.fromkeys(judges, missing),
            "assignments": jobs,
            "judge_jobs": judges,
            "references": {},
        }
    )
    assert x["all"]["counts"]["B"]["v4"] == {"missing": 15}
    assert x["all"]["counts"]["O"]["v4"] == {"missing": 15}
    assert x["no_report"] == 60 and x["judge_unavailable"] == 30
    assert not x["all"]["AB"]["gain"] and not x["all"]["AB"]["loss"]
