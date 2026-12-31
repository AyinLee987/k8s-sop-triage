"""R405. Missing answers and bad identifiers cannot pass as service decisions."""

import pytest

from scripts import ticket_first_run as r


def packet():
    plan = {
        "jobs": {"001": ["k", "first"], "002": ["j", "first"]},
        "seal": {},
        "names": ["aa"],
    }
    marks = {"service": "aa", "dispatch": "send", "sha": "c" * 64}
    records = {
        "001": {"issue": "", "marks": marks, "time": 1.5, "usage": [6, 2, 1]},
        "002": {"issue": "events", "marks": None, "time": 4.5, "usage": None},
    }
    return {
        "input": r.t.DIGEST,
        "part": {"seal": {}, "jobs": plan["jobs"], "records": records},
    }, plan


def test_decode_retain_failure():
    d, p = packet()
    first, usage = r.decode(d, p)
    assert first["k"]["service"] == "aa" and first["j"] is None
    assert usage["tokens"] == [6, 2, 1] and usage["valid"] == 1


def test_irregular_arm_and_service():
    d, p = packet()
    p["jobs"]["001"][1] = "A"
    with pytest.raises(ValueError):
        r.decode(d, p)
    d, p = packet()
    d["part"]["records"]["001"]["marks"]["service"] = "new"
    with pytest.raises(ValueError):
        r.decode(d, p)
