"""R405. P must not be asked for a judgment. Never fill missing judgments."""

from copy import deepcopy

import pytest

from scripts import ticket_audit_run as r


def fixture():
    jobs = r.t.schedule(["a", "b"])
    plan = {
        "jobs": jobs,
        "seal": dict.fromkeys(jobs, "lock"),
        "names": ["auth", "order"],
    }
    records = {}
    for j, (_, arm) in jobs.items():
        pick = {"service": "order", "sha": "a" * 64}
        if arm == "J":
            pick.update(wrong="neither")
        records[j] = {"time": 4, "marks": pick, "issue": "", "usage": [18, 9, 6]}
    packet = {"input": r.t.DIGEST, "part": {**deepcopy(plan), "records": records}}
    del packet["part"]["names"]
    slots = {a: j for j, (k, a) in jobs.items() if k == "b"}
    return plan, packet, slots


def test_partial():
    plan, packet, slots = fixture()
    records = packet["part"]["records"]
    records[slots["J"]].update(marks=None, issue="exit", usage=None)
    records[slots["P"]].update(marks=None, issue="content")
    answers, usage = r.decode(plan, packet)
    assert answers["b"] == {"J": None, "P": None}
    assert answers["a"]["J"]["wrong"] == "neither"
    assert usage == {
        "total": 4,
        "valid": 2,
        "issues": {"exit": 1, "content": 1},
        "costed": 3,
        "tokens": [54, 27, 18],
        "seconds": 16,
        "median": 4,
    }


@pytest.mark.parametrize(
    "arm,change",
    [
        ("J", {"service": "invalid"}),
        ("P", {"service": "missing"}),
        ("J", {"wrong": "unknown"}),
        ("P", {"wrong": "both"}),
        ("P", {"sha": None}),
        ("J", {"evidence": "no private fields"}),
    ],
)
def test_bad_answer(arm, change):
    plan, packet, slots = fixture()
    packet["part"]["records"][slots[arm]]["marks"].update(change)
    with pytest.raises(ValueError):
        r.decode(plan, packet)


def test_wrong_order_or_usage():
    plan, packet, slots = fixture()
    packet["part"]["jobs"][slots["J"]][1] = "P"
    with pytest.raises(ValueError):
        r.decode(plan, packet)
    plan, packet, slots = fixture()
    packet["part"]["records"][slots["P"]]["usage"] = [5, 4, 6]
    with pytest.raises(ValueError):
        r.decode(plan, packet)
