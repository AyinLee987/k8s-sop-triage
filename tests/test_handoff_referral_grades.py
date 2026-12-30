"""Withheld variants are not available to the unattended policy."""

from scripts import handoff_referral_grades as t


def bits(a, b):
    return [{"success": a}, {"success": b}]


def test_do_not_stitch_judges_across_versions():
    row = {
        "manual": True,
        "items": {"2": ["extra", "review"], "3": ["unlabeled", "unproposed"]},
    }
    marks = {(): bits(1, 0), (2,): bits(0, 1), (3,): bits(0, 0), (2, 3): bits(1, 1)}
    r = t.evaluate_one(row, marks, "success")
    assert r["open"] == [0, 0, 0, 1]
    assert r["known"] == [0, 0, 0, 0]
    assert r["now"] == [1, 0]


def test_one_true_cause_vetoes_the_entire_edit():
    row = {"manual": False, "items": {"2": ["real", "auto"], "3": ["extra", "auto"]}}
    marks = {(): bits(0, 0), (2, 3): bits(1, 1)}
    r = t.evaluate_one(row, marks, "success")
    assert r["now"] == [1, 1]
    assert r["open"] == r["known"] == [1, 0, 0, 0]


def test_no_invalid_suggestion_becomes_an_edit():
    row = {"manual": True, "items": {"2": ["extra", "unproposed"]}}
    marks = {(): bits(0, 0), (2,): bits(1, 1)}
    assert t.evaluate_one(row, marks, "success")["known"] == [0, 0, 0, 1]


def test_opportunity_under_fixed_queue():
    for i, d in enumerate(t.check()):
        for metric in t.CRITERIA:
            v = d[metric]
            assert v["opportunity"]["open"]["offered"] == []
            assert v["opportunity"]["known"]["paper"] == []
            assert len(v["opportunity"]["open"]["paper"]) == i + 1
            g = v["policies"]["guard"]["all"]
            assert g["both"] == (47 if metric == "success" else 45) + i
            assert g["known"][0] == 1
            assert g["pending"] == [12, 10][i]
