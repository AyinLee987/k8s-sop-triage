"""R408. Fail closed if a review type disappears or answers the wrong task."""

import pytest

from scripts import change_review_run as r


def example():
    jobs = r.t.order(["k"])
    plan = {"seal": dict.fromkeys(jobs, "seal"), "jobs": jobs, "names": ["x"]}
    records = {}
    for j, (_, a) in jobs.items():
        mark = {"sha": "b" * 64, "service": "x"}
        if a == "J":
            mark["wrong"] = "first"
        records[j] = {"issue": "", "time": 1.0, "usage": [27, 3, 12], "marks": mark}
    packet = {
        "input": r.t.DIGEST,
        "part": {"seal": plan["seal"], "jobs": jobs, "records": records},
    }
    return plan, packet, next(j for j, (_, a) in jobs.items() if a == "S")


def test_include_missing():
    plan, packet, j = example()
    packet["part"]["records"][j].update(issue="events", marks=None, usage=None)
    rows, usage = r.decode(plan, packet)
    assert rows["k"]["S"] is None and usage["valid"] == 2 and usage["total"] == 3


def test_reject_extra_field():
    plan, packet, j = example()
    packet["part"]["records"][j]["marks"]["wrong"] = "first"
    with pytest.raises(ValueError):
        r.decode(plan, packet)
