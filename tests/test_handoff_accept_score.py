from copy import deepcopy

import pytest

from scripts import handoff_accept_score as a


@pytest.fixture(scope="module")
def outputs():
    return a.verified()


@pytest.mark.parametrize(
    "x,y,z",
    [
        ("yes", "no", "split"),
        ("split", "yes", "split"),
        ("yes", "missing", "missing"),
        ("yes", "yes", "yes"),
    ],
)
def test_stable(x, y, z):
    assert a.combine(x, y) == a.combine(y, x) == z


@pytest.mark.parametrize(
    "panel,expected,den",
    [("G", [14, 17, 18, 17, 17, 17, 18], 18), ("F", [14, 15, 16, 17, 17, 17, 17], 19)],
)
def test_replay(outputs, panel, expected, den):
    data = outputs[panel]["summary"]
    assert [x["stable"]["yes"] for x in data.values()] == expected
    for name, item in data.items():
        assert sum(item["stable"].values()) == 19
        assert (
            item["causes"] == 29
            and item["opportunities"] == den * 2
            and item["tcp_sites"] == 3
        )
        assert item["review_cost"] == (
            0 if name == "keep" else den * (1 + (name == "agree"))
        )
        assert item["passed_available"] == sum(item["by_copy"]) - 2 * (19 - den)
        assert item["strict"] == item["stable"]["yes"]
        assert not item["new_extra"]


def test_failed_guard(outputs):
    g = outputs["G"]["summary"]
    assert g["P"]["blocked_gain"] == [["318-H03", 1], ["318-H03", 2]]
    assert g["V"]["blocked_gain"] == g["P"]["blocked_gain"]
    assert (
        not g["T"]["regression"]
        and not g["T"]["lost_credit"]
        and not g["T"]["blocked_gain"]
    )
    assert (
        g["T"]["gain"]
        == g["agree"]["gain"]
        == ["287-FL04", "287-FL03", "313-FL10", "318-H03"]
    )
    assert g["T"]["prevented_harm"] == [["313-FL08", 1]]
    assert g["all"]["by_copy"] == [17, 18]
    assert g["all"]["regression"] == ["313-FL08"]
    assert g["all"]["lost_credit"] == [["313-FL08", 1, 2]]


def test_original_reused(outputs):
    rows = outputs["G"]["rows"]
    key = "318-H01"
    assert not rows[key]["revisions"]
    unit = a.stats({key: rows[key]}, "all")
    assert unit["stable"] == {"yes": 1} and unit["opportunities"] == 0
    assert unit["passed_available"] == 0 and unit["review_cost"] == 0


def test_no_extra_credit_for_wrong_endpoint(outputs):
    stats = outputs["F"]["summary"]
    assert stats["agree"]["regression"] == ["318-H02"]
    assert stats["agree"]["lost_credit"] == [["318-H02", 1, 2], ["318-H02", 2, 2]]
    assert stats["T"]["stable"] == stats["P"]["stable"]
    assert stats["T"]["position"] == stats["P"]["position"] - 1
    assert stats["T"]["credit"] == stats["P"]["credit"]


def test_extra_and_truth_count(outputs):
    line = deepcopy(outputs["G"]["rows"]["318-H03"])
    line["revisions"][1]["extra"] = [0, 1]
    assert a.stats({"one": line}, "all")["new_extra"] == [["one", 2]]
    line["revisions"][1]["causes"].pop()
    with pytest.raises(ValueError):
        a.stats({"one": line}, "all")
