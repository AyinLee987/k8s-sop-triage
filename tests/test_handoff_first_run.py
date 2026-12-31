"""R403. Test the decision archive using fabricated replies only."""

import pytest

from scripts.handoff_first_run import unpack


def pair():
    plan = {
        "jobs": {"a": ["one", "first"], "b": ["two", "first"]},
        "seal": {},
        "names": ["x", "y"],
    }
    body = {
        "a": {
            "usage": [10, 2, 1],
            "time": 2,
            "issue": "",
            "marks": {"sha": "1" * 64, "service": "x", "dispatch": "hold"},
        },
        "b": {"usage": None, "time": 3, "issue": "exit", "marks": None},
    }
    return plan, {
        "input": "input",
        "part": {"jobs": plan["jobs"], "seal": {}, "records": body},
    }


def test_valid_and_missing():
    p, d = pair()
    answers, usage = unpack(p, d, "input")
    assert answers["one"]["first"]["service"] == "x"
    assert answers["two"]["first"] is None
    assert usage == {
        "total": 2,
        "valid": 1,
        "issues": {"exit": 1},
        "costed": 1,
        "tokens": [10, 2, 1],
        "seconds": 5,
        "median": 2.5,
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("issue", "events"),
        ("usage", [1, 2, 3]),
        ("marks", None),
        ("time", float("nan")),
    ],
)
def test_bad_record(key, value):
    p, d = pair()
    d["part"]["records"]["a"][key] = value
    with pytest.raises(ValueError):
        unpack(p, d, "input")


def test_reject_broken_binding():
    p, d = pair()
    with pytest.raises(ValueError):
        unpack(p, d, "different")
    d["part"]["records"]["a"]["marks"]["service"] = "other"
    with pytest.raises(ValueError):
        unpack(p, d, "input")
