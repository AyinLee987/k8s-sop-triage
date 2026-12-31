import pytest

from scripts import dispatch_batches as b


def answer():
    return {
        "score": 30,
        "span": [1, 4],
        "other": "x",
        "bad_quote": False,
        "bad_other": False,
    }


@pytest.mark.parametrize(
    "values",
    [
        {"score": 1.5},
        {"score": True},
        {"score": 101},
        {"other": "y"},
        {"other": "z"},
        {"span": [0, 6]},
        {"span": [2, 2]},
        {"bad_quote": True},
        {"bad_other": True},
    ],
)
def test_receipts_respect_input(values):
    with pytest.raises(ValueError):
        b.check({**answer(), **values}, 5, "y", ["x", "y"])


def test_public_join_does_not_overwrite_repeated_batches():
    keys = [str(i) for i in range(9)]
    rows = {k: {"first": {"service": "y"}} for k in keys}
    jobs = {}
    records = {}
    for arm in ("A", "B"):
        for i in (1, 2):
            j = arm + str(i)
            jobs[j] = [i, arm, "first", *(keys if i == 1 else keys[::-1])]
            items = [{**answer(), "score": int(k)} for k in jobs[j][3:]]
            records[j] = {
                "marks": {"items": items},
                "usage": [100, 20, 10],
                "issue": "",
            }
    obj = {"jobs": jobs, "seal": {}, "lengths": {k: {"first": 5} for k in keys}}
    part = {"jobs": jobs, "seal": {}, "records": records}
    records["B1"].update(marks=None, issue="exit")
    ballots = b.collect(obj, part, rows, ["x", "y"])
    assert len(ballots) == 9
    for k in keys:
        x = ballots[k, "first"]
        assert [v["score"] for v in x["A"]] == [int(k)] * 2
        assert x["B"][0] is None and x["B"][1]["score"] == int(k)
    records["A1"]["marks"]["items"][2]["other"] = "bad"
    with pytest.raises(ValueError):
        b.collect(obj, part, rows, ["x", "y"])
