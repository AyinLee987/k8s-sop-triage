"""R407. The control arm cannot be inferred from primary coverage."""

import pytest

from scripts import operation_name_run as r


def example():
    groups = {"x": {"ranks": {"X": [1]}}, "y": {"ranks": {"X": [2], "C": [1]}}}
    jobs = r.t.schedule(groups)
    plan = {"jobs": jobs, "groups": groups, "names": ["train"], "seal": {}}
    mark = {"service": "train", "dispatch": "send", "sha": "0" * 64}
    records = {
        j: {"marks": mark, "issue": "", "time": 0.1, "usage": [100, 2, 90]}
        for j in jobs
    }
    return plan, {
        "input": r.t.DIGEST,
        "part": {"jobs": jobs, "seal": {}, "records": records},
    }


def test_ineligible_not_a_failure():
    plan, packet = example()
    control = next(j for j, (k, a) in plan["jobs"].items() if a == "C")
    packet["part"]["records"][control].update(issue="events", marks=None, usage=None)
    answers, usage = r.decode(plan, packet)
    assert "C" not in answers["x"] and answers["y"]["C"] is None
    assert usage["valid"] == 4 and usage["total"] == 5


def test_invented_control():
    plan, packet = example()
    plan["groups"]["x"]["ranks"]["C"] = [3]
    with pytest.raises(ValueError):
        r.decode(plan, packet)
