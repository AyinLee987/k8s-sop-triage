"""R403. A bad session cannot silently turn into a retained decision."""

import pytest

from scripts import handoff_second_run as r


def fake():
    plan = {"names": ["a"], "jobs": r.t.schedule(["x", "y"]), "seal": {"sign": "s"}}
    marks = {"service": "a", "dispatch": "hold", "sha": "0" * 64}
    records = {
        j: {"time": 0.3, "usage": [12, 1, 2], "issue": "", "marks": marks}
        for j in plan["jobs"]
    }
    part = {"jobs": plan["jobs"], "seal": plan["seal"], "records": records}
    return plan, {"input": r.t.DIGEST, "part": part}


def test_missing_decision():
    plan, packet = fake()
    packet["part"]["records"]["003"].update(marks=None, issue="events")
    data, cost = r.decode(plan, packet)
    k, a = plan["jobs"]["003"]
    assert data[k][a] is None
    assert set(data) == {"x", "y"} and cost["valid"] == 5
    assert cost["issues"] == {"events": 1}
    assert all(set(g) == set("ABD") for g in data.values())


def test_malformed_missing_or_rebound():
    for problem in ("seal", "jobs", "records", "duplicate", "unknown"):
        p, d = fake()
        if problem in ("seal", "jobs", "records"):
            d["part"][problem] = {}
        else:
            p["jobs"]["003"][1] = p["jobs"]["001"][1] if problem == "duplicate" else "C"
        with pytest.raises(ValueError):
            r.decode(p, d)
