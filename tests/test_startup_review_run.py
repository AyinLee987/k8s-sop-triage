import pytest

from scripts import startup_review_run as r


def sample():
    plan = {
        "names": ["a", "b"],
        "jobs": {"001": ["k", "B"], "002": ["k", "D"]},
        "seal": {"model": "same"},
    }
    result = {"pick": "a", "wrong": "first", "approve": "no", "sha": "a" * 64}
    records = {
        "001": {"marks": result, "usage": [51, 2, 24], "time": 3.5, "issue": ""},
        "002": {"marks": None, "usage": None, "time": 2.5, "issue": "events"},
    }
    packet = {
        "input": r.t.DIGEST,
        "part": {
            "jobs": dict(plan["jobs"]),
            "seal": dict(plan["seal"]),
            "records": records,
        },
    }
    return plan, packet


def test_untagged_data():
    plan, p = sample()
    answers, cost = r.unpack(plan, p)
    assert answers["k"]["B"]["pick"] == "a" and answers["k"]["D"] is None
    assert cost == {
        "total": 2,
        "valid": 1,
        "costed": 1,
        "issues": {"002": "events"},
        "tokens": [51, 2, 24],
        "seconds": 6,
        "median": 3,
    }


@pytest.mark.parametrize(
    "op", ["remap", "model", "issue", "usage", "name", "sha", "time", "drop", "dupe"]
)
def test_guard(op):
    plan, p = sample()
    part = p["part"]
    a = part["records"]["001"]
    if op == "remap":
        part["jobs"]["001"] = ["k", "A"]
    elif op == "model":
        part["seal"]["model"] = "different"
    elif op == "issue":
        a["issue"] = "exit"
    elif op == "usage":
        a["usage"][0] = 2
    elif op == "name":
        a["marks"]["pick"] = "other"
    elif op == "sha":
        a["marks"]["sha"] = "0"
    elif op == "time":
        a["time"] = float("nan")
    elif op == "drop":
        del part["records"]["002"]
    else:
        part["jobs"]["001"][1] = "D"
    with pytest.raises((ValueError, AssertionError, RuntimeError)):
        r.unpack(plan, p)
