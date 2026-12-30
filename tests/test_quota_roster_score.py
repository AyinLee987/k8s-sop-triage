from fractions import Fraction

import pytest

from scripts import quota_roster_score as s


@pytest.fixture(scope="module")
def output():
    return s.verified()


def test_equal_budget_boundary():
    truth = {
        "a": {"service": "x", "issue": "correct"},
        "b": {"service": "x", "issue": "location"},
        "c": {"service": None, "issue": None},
    }
    rows = {
        k: {"choices": {"ratio": {"selected": "x", "high": score}}}
        for k, score in zip("abc", ["1", "1/2", "1/2"], strict=True)
    }
    z = s.budget(rows, truth, "ratio", 2)
    assert z["weight"] == "1/2"
    assert z["correct"] == "3/2" and z["new"] == "1/2" and z["no_cpu"] == "1/2"
    assert z["tie"] == ["b", "c"] and z["above"] == ["a"]


def test_classification():
    assert s.result(None, {"service": None}) == "none"
    assert s.result("x", {"service": None}) == "no_cpu"
    assert s.result("x", {"service": "x", "issue": "mechanism"}) == "missed_item"
    assert s.result("x", {"service": "y", "issue": "location"}) == "wrong"


@pytest.mark.parametrize(
    "group,actual,volume",
    [
        ("first", [0, 6, 7], 42),
        ("paired", [0, 5, 6, 14], 14),
        ("drop", [0, 2, 2, 4], 7),
    ],
)
def test_counts(output, group, actual, volume):
    d = output["tables"][group]
    assert [r["correct"] for r in d.values()] == actual
    for p, row in d.items():
        assert row["issued"] == volume
        assert sum(row["counts"].values()) == volume
        assert row["missed_items"] == (["FL08-r1"] if p == "reference" else [])
        assert sum(sum(r.values()) for r in row["by_case"].values()) == volume
        assert row["items_visible"] == {"first": 21, "paired": 14, "drop": 4}[group]


def test_no_switch_or_lookahead():
    frozen = s.ro.verified()
    for k, item in frozen["paired"].items():
        assert item["table"] == frozen["first"][k]["table"]
        assert item["at"] >= item["table"][0]
        assert item["choices"] == frozen["first"][k]["choices"]
    for i in (1, 2, 3):
        first = frozen["first"][f"FL08-r{i}"]
        assert all(
            first["choices"][p]["selected"] == "shippingservice"
            for p in ("count", "ratio")
        )


def test_matched_budget(output):
    rows = output["budget"]
    assert rows["ratio"]["correct"] == "2" and rows["count"]["correct"] == "4"
    for b in rows.values():
        assert len(b["above"]) + len(b["tie"]) * Fraction(b["weight"]) == 14
        assert not Fraction(b["new"])
        assert sum(Fraction(b[k]) for k in ("correct", "no_cpu", "wrong")) == 14
