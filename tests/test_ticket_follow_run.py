"""R405. Preserve rejected follow-up calls, and detect relabeling."""

import pytest

from scripts import ticket_follow_run as r


def example():
    plan = {"names": ["a"], "seal": {"sign": "ok"}, "jobs": r.t.schedule(["x", "y"])}
    m = {"sha": "c" * 64, "service": "a", "dispatch": "hold"}
    records = {
        k: {"marks": m, "time": 1, "issue": "", "usage": [10, 2, 7]}
        for k in plan["jobs"]
    }
    packet = {
        "input": r.t.DIGEST,
        "part": {"jobs": plan["jobs"], "seal": plan["seal"], "records": records},
    }
    return plan, packet


def test_missing():
    plan, d = example()
    d["part"]["records"]["003"].update(issue="events", marks=None, usage=None)
    rows, cost = r.decode(plan, d)
    key, arm = plan["jobs"]["003"]
    assert rows[key][arm] is None and cost["total"] == 8 and cost["valid"] == 7


def test_invalid():
    plan, d = example()
    plan["jobs"]["001"][1] = "wrong"
    with pytest.raises(ValueError):
        r.decode(plan, d)
    plan, d = example()
    d["part"]["records"]["002"]["marks"]["service"] = "unknown"
    with pytest.raises(ValueError):
        r.decode(plan, d)
