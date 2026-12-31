from copy import deepcopy

import pytest

from scripts import cart_share_result as s

t = s.t


def packet():
    d = t.verified()
    items = d["tickets"]
    p = {"plan": t.DIGEST}
    before = {}
    for phase, part in [("first", "front"), ("follow", "back")]:
        task = t.stage(items, d[part], before or None)
        records = {}
        for j, (k, arm) in task.jobs.items():
            variant = items[k]["variants"][arm]
            mark = t.mark(
                {
                    "share": variant["expected"],
                    "record": variant["card"]["请求号"],
                    "evidence": "synthetic",
                }
            )
            records[j] = {
                "issue": "",
                "usage": [102, 12, 50],
                "marks": mark,
                "time": 1.0,
            }
            if arm == "first":
                before[k] = mark
        p[phase] = {"seal": task.seal(), "jobs": task.jobs, "records": records}
    return p


def test_new_information_is_not_correction():
    d = s.analyze(packet())
    assert d["cost"]["calls"] == 40 and not d["measure"]["advance"]
    assert d["measure"]["counts"]["first"]["full"] == 8
    assert d["measure"]["counts"]["b25"]["transitions"] == {
        "new_evidence": 4,
        "retained": 4,
    }
    assert d["measure"]["counts"]["b100"]["transitions"] == {"retained": 8}


def test_two_windows_and_a_regression():
    answers, _ = s.run.decode(packet())
    cases = t.verified()["tickets"]
    for k in ["p049", "p065"]:
        answers[k]["r25"]["share"] = "unknown"
    report = s.evaluate(cases, answers)
    assert report["counts"]["r25"]["actions"]["defer"] == 2
    assert report["advance"]
    answers["p049"]["b100"]["share"] = "over"
    report = s.evaluate(cases, answers)
    assert report["counts"]["b100"]["actions"]["unsupported"] == 1
    assert report["compared"]["100"]["lost"] == ["p049"] and not report["advance"]


def test_reversal_missing_and_reference():
    data = packet()
    broken = deepcopy(data)
    broken["first"]["records"]["001"]["marks"]["record"] = "none"
    with pytest.raises(ValueError):
        s.run.decode(broken)
    answers, _ = s.run.decode(data)
    cases = t.verified()["tickets"]
    answers["p017"]["b100"]["share"] = "over"
    answers["p065"]["r100"] = None
    answers["p100"]["r25"]["record"] = "none"
    r = s.evaluate(cases, answers)
    assert r["counts"]["r100"]["transitions"]["missing"] == 1
    assert r["counts"]["b100"]["actions"]["reverse"] == 1
    assert r["counts"]["r25"]["wrong_reference"] == 1
    assert r["compared"]["100"]["paired"] == 7


def test_lucky_guess_is_not_self_correction():
    wrong = {"full": False, "expected": "unknown", "choice": "over"}
    right = {"full": True, "expected": "over", "choice": "over"}
    assert s.transition(wrong, right) == "unchanged_now_supported"
    assert s.transition({**wrong, "choice": "under"}, right) == "corrected"
