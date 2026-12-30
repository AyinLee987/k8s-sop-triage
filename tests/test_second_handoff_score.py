from fractions import Fraction
from math import comb

import pytest

from scripts import second_handoff_score as s


@pytest.fixture(scope="module")
def panels():
    return s.verified()


@pytest.mark.parametrize(
    "arm,yes,consensus,none,failed,eligible,eligible_fail",
    [
        ("A", [4, 2, 4, 4, 4, 5], 12, 10, 10, 9, 7),
        ("B", [4, 3, 4, 5, 5, 5], 10, 9, 7, 6, 4),
    ],
)
def test_consensus(panels, arm, yes, consensus, none, failed, eligible, eligible_fail):
    x = panels[arm]
    d = x["diagnosis"]
    assert len(d["unreadable"]) == 4
    assert len(d["neither"]) == none and len(d["failed_original"]) == 11
    assert len(d["repairable"]) + none == 11
    assert len(d["same"]) == consensus and len(d["same_both_fail"]) == failed
    assert (
        len(d["agree_eligible"]) == eligible
        and len(d["eligible_both_fail"]) == eligible_fail
    )
    assert [r["stable"]["yes"] for r in x["results"].values()] == yes
    for row in x["results"].values():
        assert sum(row["stable"].values()) == 15
        assert sum(row["by_case"].values()) == row["stable"]["yes"]
        assert row["causes"] == 18


def test_trade_off(panels):
    a, b = [panels[k]["results"] for k in ("A", "B")]
    assert a["demand"]["regression"] == ["FL10-r2"]
    assert a["agree"]["lost_credit"] == [["FL10-r2", 1, 1], ["FL10-r2", 2, 1]]
    assert b["demand"]["regression"] == []
    assert not a["one"]["regression"]
    assert b["one"]["blocked_gain"] == [["FL08-r3", 2]]
    for v in [a, b]:
        assert v["demand"]["calls"] == [27, 27] and v["agree"]["calls"] == [30, 30]
        assert (
            v["demand"]["gain"] == v["agree"]["gain"] == v["one"]["gain"] == ["FL07-r2"]
        )
        assert not v["one"]["lost_credit"] and not v["one"]["new_extra"]


@pytest.mark.parametrize(
    "arm,means,costs", [("A", ["4", "4"], [19, 18]), ("B", ["17/4", "53/12"], [18, 20])]
)
def test_exhaustive(panels, arm, means, costs):
    x = panels[arm]
    assert x["results"]["one"]["calls"] == costs
    for j, z in enumerate(x["matching"]):
        assert z["pool"] == 12 and len(z["picked"]) == costs[j] - 15
        assert (
            comb(12, costs[j] - 15)
            == z["combinations"]
            == sum(n for _, n in z["histogram"])
        )
        assert z["mean"] == means[j]
        assert Fraction(z["mean"]) < z["score"] == 5
        assert sum(n for p, n in z["histogram"] if p >= 5) == z["at_least"]


def test_empty_budget():
    assert s.matched({}, 0) == {
        "pool": 0,
        "picked": [],
        "combinations": 1,
        "histogram": [[0, 1]],
        "mean": "0",
        "score": 0,
        "higher": False,
        "at_least": 1,
    }
