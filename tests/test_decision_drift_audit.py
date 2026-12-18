"""Learning-grade matching is separate from localization. No real archive is used."""

from copy import deepcopy

import pytest

from scripts import decision_drift_audit as audit


def _sample():
    flags = {
        "tool_error": True,
        "preview": False,
        "conflict": True,
        "issue": True,
        "syntax": False,
        "tool_conflict": False,
        "report_conflict": True,
    }
    return {
        "A-r1": flags,
        "A-r2": {**flags, "report_conflict": False, "conflict": False, "syntax": True},
        "B-r1": {**flags, "tool_error": False, "report_conflict": False, "tool_conflict": True},
    }


def test_do_not_confuse_a_failure_with_a_proven_wrong_step():
    screens = _sample()
    grades = {"A-r1": False, "A-r2": False, "B-r1": True}
    before = deepcopy((screens, grades))
    view = audit.compare(screens, grades)
    assert view["total"] == {"runs": 3, "question_count": 2, "failed": 2, "passed": 1}
    assert view["tool_error"]["failed"] == 2 and view["tool_error"]["question_count"] == 1
    assert view["preview"]["runs"] == 0 and view["report_conflict"]["failed"] == 1
    assert view["not_flagged"]["failed"] == 1 and view["tool_conflict"]["passed"] == 1
    assert view["conflict"]["failed"] == view["conflict"]["passed"] == 1
    assert view["syntax_only"] == view["syntax"] and view["syntax_only"]["failed"] == 1
    assert view["issue"] == view["total"] and view["no_issue"]["runs"] == 0
    assert (screens, grades) == before


def test_issue_must_equal_union_without_double_counting():
    screens = _sample()
    grades = dict.fromkeys(screens, False)
    screens["B-r1"]["syntax"] = True
    view = audit.compare(screens, grades)
    assert view["syntax"]["runs"] == 2 and view["syntax_only"]["runs"] == 1
    assert view["issue"]["runs"] == 3
    screens["B-r1"]["issue"] = False
    with pytest.raises(ValueError):
        audit.compare(screens, grades)


@pytest.mark.parametrize("damage", ["drop", "extra", "numeric", "overlap", "untyped", "unknown"])
def test_reject_bad_denominators(damage):
    screens = _sample()
    grades = dict.fromkeys(screens, False)
    if damage == "drop":
        del grades["A-r1"]
    elif damage == "extra":
        grades["new"] = True
    elif damage == "numeric":
        grades["B-r1"] = 1
    elif damage == "overlap":
        screens["A-r1"]["tool_conflict"] = True
    elif damage == "untyped":
        screens["B-r1"]["tool_error"] = 0
    else:
        screens["A-r1"]["private"] = True
    with pytest.raises(ValueError):
        audit.compare(screens, grades)


def test_aborted_scan_never_opens_label_file(monkeypatch):
    def rows():
        yield "A", [], []
        raise ValueError("stopped")

    monkeypatch.setattr(audit.redecision, "histories", rows)
    monkeypatch.setattr(audit, "screen", lambda m: {})
    monkeypatch.setattr(audit.compare_grades, "load", lambda p: pytest.fail("read grade before screen"))
    with pytest.raises(ValueError, match="stopped"):
        audit.collect()
