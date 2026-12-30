"""A service mentioned in the first row need not preserve a separate cause."""

import pytest

from scripts import impact_whole_score as s


def test_document_grade_cannot_hide_secondary_damage():
    pairs = {
        ("c", "original"): ["graded", "frontend_correct"],
        ("c", "annex"): ["graded", "frontend_correct"],
        ("d", "original"): ["graded", "passed"],
        ("d", "annex"): ["grade_missing"],
        ("p", "original"): ["graded"],
        ("p", "annex"): ["graded", "passed"],
    }
    keys = {"c", "d", "p"}
    data = s.group_effect(keys, pairs, {"c", "d"}, {"d"}, keys)
    assert data["cpu_service_absent"] == ["c"]
    assert data["cpu_removed"] == ["c", "d"]
    assert data["cpu_still_scored"] == ["c"]
    assert data["payment_removed"] == data["gain"] == ["p"]
    assert data["missing"] == ["d"]
    assert data["regression"] == []


def test_review_votes_cannot_bridge_repetitions():
    jobs = s.q.design("review")
    ref = ["explains", 2, 4]
    rows = {}
    for j, (k, a, r) in jobs.items():
        if a == "plain":
            rows[j] = {"marks": None, "issue": "events"}
            continue
        rows[j] = {
            "marks": {"evidence": [[2, ([] if r == 1 else ref), ref]]},
            "issue": "",
        }
    result, answers = s.classify(rows)
    assert len(result["no1"]) == 32
    assert not result["no2"] and not result["noBoth"] and not result["plainBoth"]
    assert set(answers.values()) == {"missing", "conflict", "outside"}
    rows["001"] = {"marks": {"evidence": [[1, [], ref]]}, "issue": ""}
    with pytest.raises(ValueError):
        s.classify(rows)


def test_reused_grades_for_unedited_reports_do_not_fill_missing_new_reads():
    panels = {
        k: {j: {"marks": None, "issue": "events"} for j in s.q.design(k)}
        for k in ("review", "grade")
    }
    d = s.combine(panels)
    assert len(d["prior_passed"]) == 16 and len(d["drift"]) == 32
    assert len(d["results"]["untouched"]["missing"]) == 32
    assert d["results"]["noBoth"] == d["results"]["untouched"]
    assert len(d["results"]["all"]["cpu_service_absent"]) == 23
    assert not d["results"]["all"]["gain"]


def test_retained_evidence_does_not_replace_the_active_cause():
    obj = s.check()
    d = obj["score"]
    r = d["results"]
    assert d["drift"] == {} and all(not z["missing"] for z in r.values())
    assert len(r["untouched"]["pass"]) == len(r["plainBoth"]["pass"]) == 16
    assert len(r["noBoth"]["pass"]) == len(r["noBoth"]["strict"]) == 21
    assert len(r["noBoth"]["gain"]) == 5 and not r["noBoth"]["regression"]
    assert r["noBoth"]["gain"] == r["noBoth"]["payment_removed"]
    assert not r["noBoth"]["cpu_removed"]
    assert len(r["all"]["cpu_removed"]) == 24
    assert len(r["all"]["cpu_service_absent"]) == 23
    assert r["all"]["cpu_service_absent"] == r["all"]["cpu_still_scored"]
    assert all(
        not x["noBoth"]["passed"] and x["all"]["passed"] for x in d["fv08"].values()
    )
    assert [
        k
        for k, v in s.all_grades(obj["panels"]["grade"])[0].items()
        if "pass_disputed" in v
    ] == [("014", "annex")]
