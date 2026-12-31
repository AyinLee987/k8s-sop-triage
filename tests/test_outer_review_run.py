"""R421. Validate all tasks without letting missing calls masquerade as service errors."""

from copy import deepcopy

import pytest

from scripts import outer_review_run as run


def fixture():
    plan = run.h.get(run.t.DOC)
    stage = plan["stages"]["one"]
    marks = {"service": stage["names"][0], "dispatch": "hold", "sha": "b" * 64}
    rows = {
        j: {"time": 1.0, "marks": marks, "usage": [10, 2, 5], "issue": ""}
        for j in stage["jobs"]
    }
    packet = {
        "input": run.t.DIGEST,
        "stage": "one",
        "part": {"jobs": stage["jobs"], "seal": stage["seal"], "records": rows},
    }
    return plan, packet


def test_no_backfill_after_audit_failure():
    plan, packet = fixture()
    row = packet["part"]["records"]["015"]
    k, a = packet["part"]["jobs"]["015"]
    row.update(issue="events", marks=None, usage=None)
    answers, usage = run.decode(plan, packet, "one")
    assert answers[k][a] is None and usage["valid"] == usage["costed"] == 38
    assert usage["total"] == 39 and usage["tokens"] == [380, 76, 190]


def test_reject_silent_job_change_or_stale_prompt():
    plan, packet = fixture()
    with pytest.raises(ValueError):
        run.decode(plan, packet, "two")
    other = deepcopy(packet)
    other["part"]["seal"]["sign"] = "0" * 64
    with pytest.raises(ValueError):
        run.decode(plan, other, "one")
    broken = deepcopy(packet)
    del broken["part"]["records"]["003"]
    with pytest.raises(ValueError):
        run.decode(plan, broken, "one")
