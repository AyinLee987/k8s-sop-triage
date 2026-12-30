"""Counterfactual counts have six denominators per arm, including absent reports."""

import pytest

from scripts import probe_success_score as t

p = t.p


def revise(mark):
    return {
        "issue": "" if mark else "missing",
        "marks": mark,
        "usage": [100, 50, 30] if mark else None,
    }


def data(*, missing=None):
    by_job = p.fixed()["schedule"]
    answers = {t.ORIGINAL: "原稿"}
    reports = {}
    for j, key in by_job.items():
        if tuple(key) == missing:
            reports[j] = revise(None)
            continue
        answers[tuple(key)] = "改稿"
        reports[j] = revise(
            {"refs": ["E12"], "located": True, "basis": True, "status": "complete"}
        )
    stage = p.grades(answers)
    return {
        "reviews": reports,
        "jobs": stage.jobs,
        "grades": {j: revise(mark()) for j in stage.jobs},
    }


def mark(network="对", *, cpu="对", extra=0):
    ok = network == cpu == "对" and extra == 0
    return {
        "success": ok,
        "strict": ok,
        "causes": [["对", cpu], ["对", network]],
        "extra": extra,
    }


def votes(d, arm, i, x, y):
    for j, (a, k, z) in d["jobs"].items():
        if (a, k) == (arm, i):
            d["grades"][j] = revise((x, y)[z - 1])


def boundary():
    d = data()
    unsure = mark("如实未定")
    for a, n in zip(p.ARMS, [3, 5, 4, 5], strict=True):
        for i in range(n + 1, 7):
            votes(d, a, i, unsure, unsure)
    return d


def test_passing_at_the_boundary_is_sensitive_to_one_report():
    result = t.score(boundary())
    f = result["decision"]
    assert f["advance"] and f["safe"] and f["advance_with_unclear_controls_passing"]
    assert f["one_count_changes_decision"] == [["C", 1], ["D", -1], ["E", 1], ["F", -1]]
    assert (f["D-C"], f["F-E"], f["E-C"]) == (2, 1, 1)
    assert result["arms"]["C"]["causes"][1]["mechanism"] == {"对": 3, "如实未定": 3}
    assert result["arms"]["C"]["causes"][0]["credited"] == 6
    assert result["arms"]["C"]["citations"]["focus_cited"] == 6


def test_does_not_treat_single_vote_as_passing_or_independent():
    d = boundary()
    votes(d, "C", 5, mark("没定"), mark())
    votes(d, "C", 6, mark("错"), None)
    out = t.score(d)
    assert out["decision"]["advance"]
    assert not out["decision"]["advance_with_unclear_controls_passing"]
    assert out["arms"]["C"]["success"] == {"yes": 3, "no": 1, "missing": 1, "split": 1}
    assert (
        out["arms"]["C"]["vote_disagreement"]
        == out["arms"]["C"]["label_disagreement"]
        == 1
    )
    assert out["cost"]["grades"]["recorded"] == 49
    assert out["cost"]["grades"]["calls"] == 50


@pytest.mark.parametrize("arm", ["D", "F"])
@pytest.mark.parametrize("reason", ["cart", "extra", "invalid", "ungraded"])
def test_no_advance_if_recovery_loses_the_first_cause_or_has_extra_or_missing(
    arm, reason
):
    d = boundary()
    j = next(k for k, v in p.fixed()["schedule"].items() if v == [arm, 6])
    if reason == "invalid":
        d["reviews"][j]["marks"]["status"] = "short"
    elif reason == "ungraded":
        votes(d, arm, 6, mark("没定"), None)
    else:
        m = mark(cpu="错") if reason == "cart" else mark(extra=1)
        votes(d, arm, 6, mark("没定"), m)
    f = t.score(d)["decision"]
    assert not f["advance"] and not f["safe"] and f["D-C"] == 2 and f["F-E"] == 1


def test_omit_no_report_from_denominator_and_grade_no_missing_output():
    d = data(missing=("F", 6))
    a = t.score(d)
    assert a["cost"]["grades"]["calls"] == 48 and a["cost"]["reviews"]["calls"] == 24
    assert a["arms"]["F"]["success"] == {"missing": 1, "yes": 5}
    assert a["arms"]["F"]["citations"]["complete"] == 5
    assert not a["decision"]["safe"]
    assert a["original"]["reports"] == 1


@pytest.mark.parametrize(
    "issue", ["job", "vote", "invalid_ref", "dupe_ref", "absent", "extra", "cost"]
)
def test_reject_a_misaligned_record(issue):
    d = data()
    first = d["grades"]["001"]
    if issue == "job":
        d["jobs"]["001"] = d["jobs"]["002"]
    elif issue == "vote":
        first["marks"]["success"] = False
    elif issue in ("invalid_ref", "dupe_ref"):
        d["reviews"]["001"]["marks"]["refs"].append(
            "E94" if issue == "invalid_ref" else "E12"
        )
    elif issue == "absent":
        del d["reviews"]["002"]
    elif issue == "extra":
        first["issue"] = "missing"
    elif issue == "cost":
        first["usage"][2] = 101
    with pytest.raises(ValueError):
        t.score(d)


def test_secondary_tie_or_main_gain_of_one_stops():
    for arm in ("C", "E"):
        d = boundary()
        votes(d, arm, 6, mark(), mark())
        assert not t.score(d)["decision"]["advance"]
    d = data()
    assert not t.score(d)["decision"]["advance"]
    assert t.score(d)["decision"]["one_count_changes_decision"] == []


def test_release_one_incident_and_no_inferred_switches():
    stats = t.verified()
    assert stats["original"]["success"] == {"yes": 1}
    assert stats["decision"]["advance"]
    assert stats["decision"]["passes"] == {"C": 2, "D": 6, "E": 5, "F": 6}
    assert stats["decision"]["one_count_changes_decision"] == [["E", 1], ["F", -1]]
    for arm, g in stats["arms"].items():
        assert g["label_disagreement"] == g["any_extra"] == 0
        assert g["causes"][0]["credited"] == g["citations"]["focus_cited"] == 6
        assert g["causes"][1]["position"] == {"对": 6}
        assert g["causes"][1]["mechanism"].get("如实未定", 0) == {"C": 4, "E": 1}.get(
            arm, 0
        )
    rows = p.prior.load_inputs()["observations"][p.CASE]["probe"]["rows"]
    other = [
        r
        for r in rows
        if r["service"] != "recommendationservice" and r["mode"] == "grpc"
    ]
    assert len(other) == len({r["service"] for r in other}) == 8
    assert sum(r["success"] for r in other) == 149 and all(
        r["failed"] == 0 for r in other
    )


def test_misaligned_review_or_grade_digest_cannot_replace_the_release():
    for key in ("grade_digest", "reviews"):
        d = t.h.get(t.DOC)["data"]
        d[key] = "different"
        with pytest.raises(ValueError):
            t.frozen(d)
