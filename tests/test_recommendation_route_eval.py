import copy
from collections import Counter

import pytest

from experiments.business import recommendation_route_eval as route


@pytest.mark.parametrize("tick", [1, 1000])
def test_empirical_signature(tick):
    rows = route.load()
    x = route.measure(rows, tick, "NF", "compatible")
    stats = route.summarize(x)
    assert stats["matched"] == (30 if tick == 1 else 28)
    assert stats["unknown"] == (34 if tick == 1 else 36)
    assert stats["same_as_measured"] == 64
    assert stats["full"] == 58 and stats["plan_disagreement"] == 6
    assert not stats["wrong"] and not stats["miss"]
    assert stats["extra"] == 3 and not stats["extra_vs_measured"]
    assert not stats["nonoverlap"]
    assert Counter(r["id"] for r in x if r["predicted"] != r["expected"]) == {
        "p13": 1,
        "p16": 2,
        "p17": 1,
        "p30": 2,
    }
    assert {r["predicted"] for r in x if r["mode"] == "split"} == {"FFSF", "FFFS"}
    assert sum(r["predicted"] == "FSSF" for r in x) == 4
    assert stats["gray"] == 8
    assert all(
        route.summarize(route.measure(rows, tick, v, "compatible"))["same_as_measured"]
        < 64
        for v in ("N", "F")
    )


def test_unresolved_identity_and_changed_priorities_are_different():
    rows = route.load()
    stats = route.summarize(route.measure(rows, 1, "NF", "order"))
    assert stats["wrong"] == 2 and stats["same_as_measured"] == 64
    coarse = route.summarize(route.measure(rows, 1000, "NF", "order"))
    assert coarse["unknown"] == 36 and coarse["same_as_measured"] == 28


@pytest.mark.parametrize("view", route.VIEWS)
def test_matching_is_invariant_to_flow_table_order(view):
    rows = route.load()
    earlier = route.measure(rows, 1000, view, "compatible")
    for r in rows:
        r["flows"].reverse()
    assert route.measure(rows, 1000, view, "compatible") == earlier


def test_projection_has_no_side_channel_from_validation_fields():
    row = route.load()[17]
    changed = copy.deepcopy(row)
    for f in changed["flows"]:
        f["stream"] = None
    for c in changed["clients"]:
        del c["stream"], c["inside"], c["variant"]
    del changed["mode"]
    assert route.visible(changed, "N", 1) == route.visible(row, "N", 1)


def test_can_keep_common_conclusions_when_delivery_changes_identity():
    c = [100, 200400, 201000]
    flows = [[150, 200300, 175, 190000], [155, 200310, 180, 1000]]
    assert route.agree(c, flows, {0, 1}, "NF", 1) == "F??F"
    assert route.agree(c, flows, set(), "NF", 1) == "???F"
    assert route.agree(c, flows, {0}, "NF", 1) == "FFSF"


@pytest.mark.parametrize(
    "failure", ["broken", "wrong_label", "repeat", "missing", "timing"]
)
def test_invalid_archives_never_scored(failure):
    rows = route.load()
    if failure == "missing":
        rows.pop()
    elif failure == "wrong_label":
        rows[6]["mode"] = "other"
    elif failure == "repeat":
        rows[6]["clients"][0]["stream"] = rows[6]["clients"][1]["stream"]
    elif failure == "timing":
        rows[6]["flows"][0]["stamps"][2] = 1
    else:
        rows[6]["clients"][0]["inside"][2] = 0
    with pytest.raises(ValueError):
        route.measure(rows, 1, "NF", "compatible")
