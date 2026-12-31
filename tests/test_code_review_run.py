"""R406. A failed judgment is missing, never replaced by another response."""

import pytest

from scripts import code_review_run as r


def packet():
    plan = {"names": ["a", "b"], "jobs": {"001": ["x", "first"]}, "seal": {}}
    entry = {
        "time": 1,
        "issue": "",
        "marks": {"service": "b", "dispatch": "hold", "sha": "1" * 64},
        "usage": [20, 4, 12],
    }
    return plan, {
        "input": r.t.DIGEST,
        "part": {"jobs": plan["jobs"], "seal": {}, "records": {"001": entry}},
    }


def test_preserve_missing():
    plan, data = packet()
    assert r.decode(plan, data)[0]["x"]["service"] == "b"
    data["part"]["records"]["001"].update(issue="events", marks=None, usage=None)
    rows, usage = r.decode(plan, data)
    assert rows == {"x": None}
    assert usage["valid"] == 0 and usage["total"] == 1


def test_incorrect_arm():
    plan, data = packet()
    plan["jobs"]["001"][1] = "review"
    with pytest.raises(ValueError):
        r.decode(plan, data)
