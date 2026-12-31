"""R422. Verify grouping and refusal to count partial runs."""

import pytest

from scripts import withdraw_wait_result as v


def fixture():
    plan = v.h.get(v.t.DOC)

    def record():
        return {
            "marks": {"service": plan["names"][0], "dispatch": "hold", "sha": "1" * 64},
            "issue": "",
            "usage": [80, 10, 20],
            "time": 1.0,
        }

    part = {
        "seal": plan["seal"],
        "jobs": plan["jobs"],
        "records": {k: record() for k in plan["jobs"]},
    }
    return plan, {"input": v.t.DIGEST, "part": part}


def test_reports_delay_and_loss_only_once_each():
    plan, d = fixture()
    out = v.report(*v.run.decode(plan, d), v.reference.verified()["labels"])
    assert not out["score"]["passed"]
    assert out["usage"]["total"] == 52 and out["score"]["all"]["complete"] == 13
    assert out["score"]["groups"]["delay"]["n"] == 8
    assert out["score"]["groups"]["loss"]["n"] == 5
    d["part"]["records"]["001"].update(issue="events", marks=None, usage=None)
    answers, usage = v.run.decode(plan, d)
    assert usage["valid"] == 51
    missing = v.report(answers, usage, v.reference.verified()["labels"])
    assert missing["score"]["all"]["complete"] == 12
    assert not missing["score"]["gate"]["complete"]


def test_wrong_source_or_missing_job_rejected():
    plan, data = fixture()
    with pytest.raises(ValueError):
        v.run.decode(plan, {**data, "input": "a" * 64})
    del data["part"]["records"]["002"]
    with pytest.raises(ValueError):
        v.run.decode(plan, data)
