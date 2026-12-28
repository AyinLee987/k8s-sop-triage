import pytest

from scripts import rejection_review as rv


def rows():
    values = {
        "versions": ["甲", "乙", "丙", "丁"],
        "issues": [{"first": 2, "exact": True}],
    }
    output = {key: (values, {"usage": {}}) for key in rv.trial.design()}
    output["04"] = (None, {})
    return list(rv.raw_scores(output, "M " * 69, "M " * 68 + "X!"))


def test_review_keeps_incomplete_attempt():
    report = rows()
    rv.check(report)
    assert len(report) == 24 and not report[3]["valid"]
    assert sum("?" in row.get("paired", "") for row in report) == 1
    assert all(row["cited"] == "2" for row in report if row["valid"])
    assert sum("!" in row.get("b", "") for row in report) == 1
    assert not any("甲" in str(row) or "丁" in str(row) for row in report)


@pytest.mark.parametrize(
    "key,value",
    [
        ("session", "77"),
        ("trial", 100),
        ("view", "BBB"),
        ("paired", "XXX"),
        ("cited", "222"),
        ("a", "C C"),
        ("card", "2|2|3"),
    ],
)
def test_changed_record(key, value):
    report = rows()
    report[0][key] = value
    with pytest.raises(ValueError):
        rv.check(report)


@pytest.mark.parametrize("vote", ["", "CE", "M!!", "U! C", "Z", "!"])
def test_unrecognized_vote(vote):
    with pytest.raises(ValueError):
        rv.parse(vote, 1)


def test_fixed_ballots_and_manual_final_reading():
    import csv

    with rv.DATA.open(encoding="utf8", newline="") as fp:
        published = list(csv.DictReader(fp))
    rv.check(published)
    assert all(r["a"] == r["b"] and "!" not in r["a"] for r in published)
    assert sum(r["paired"].count("C") for r in published) == 40
    assert sum(r["paired"].count("U") for r in published) == 32
    assert all(r["final"] == r["view"][-1] for r in published)
    assert [(r["session"], r["cited"]) for r in published if int(r["reports"])] == [
        ("01", "3")
    ]
    for group, known in [("start", 8), ("duration", 4)]:
        assert (
            sum(r["paired"][1] == "C" for r in published if r["first"] == group)
            == known
        )
