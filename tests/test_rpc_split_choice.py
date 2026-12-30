"""Synthetic registrations and continuations only. No snapshots or model calls."""

import json
from copy import deepcopy

import pytest

from scripts import rpc_split_choice as c


def timing(before=180, catalog=5, after=5, n=36):
    return {
        k: {"n": n, "median_ms": v if n else None, "slow": n if v > 150 else 0}
        for k, v in (
            ("total", before + catalog + after),
            ("before", before),
            ("catalog", catalog),
            ("after", after),
        )
    }


@pytest.fixture
def inputs():
    expected = {"H01": "network", "H02": "before", "H03": "after", "H04": "shared"}
    rows, pages = {}, {}
    for case, mode in expected.items():
        side = "path" if mode == "network" else "service"
        page = {
            "network": timing(4, 290, 3),
            "before": timing(),
            "after": timing(7, 10, 163),
            "shared": timing(),
        }[mode]
        pages[case] = {"timing": page, "route": [c.fixture.NAME, side]}
        part = "before" if mode == "shared" else "undecided"
        base = {"side": side, "part": part, "parallel": "cartservice"}
        rows[case] = {}
        for rep in ("1", "2"):
            row = {k: base.copy() for k in c.TOOLS}
            row["first"] = {**base, "tool": "total"}
            if mode in ("before", "after"):
                row["split"]["part"] = mode
            rows[case][rep] = row
    return rows, pages, expected


def test_registration_denominators_and_rule_coverage(inputs):
    saved = deepcopy(inputs)
    result = c.score(*inputs)
    assert inputs == saved
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert set(result["arms"]) == {"first", "none", "tcp", "total", "split", "free"}
    for group in result["arms"].values():
        assert group["n"] == 8
        assert all(sum(group[k].values()) == 8 for k in c.AXES)
    assert result["arms"]["free"] == result["arms"]["total"]
    assert result["tools"]["total"] == 8
    assert result["arms"]["split"]["joint"]["correct"] == 8
    assert result["arms"]["split"]["part"]["na"] == 2
    assert result["rules"]["always_service"]["side"]["correct"] == 3
    assert result["rules"]["always_service"]["joint"]["correct"] == 0
    assert result["rules"]["tcp"]["side"]["correct"] == 4
    assert result["rules"]["tcp"]["joint"]["correct"] == 1
    assert result["rules"]["split"]["joint"]["correct"] == 3
    assert result["cases"]["H01"]["rules"]["split"]["choice"] == {
        "side": "undecided",
        "part": "catalog",
    }
    assert result["cases"]["H04"]["gate"]["met"] is None
    decision = result["decision"]
    assert decision["extra_value"] and not decision["losses"]
    assert decision["gains"] == decision["replacement_gains"]
    assert len(decision["gains"]) == 4
    assert decision["rule_covers_gains"] and decision["rule_covers_replacements"]
    assert not decision["consider_validation"] and not decision["auto_adopt"]


def test_free_selection_reuses_each_actual_continuation(inputs):
    rows, _, _ = inputs
    for (case, rep), tool in zip(
        [("H02", "1"), ("H02", "2"), ("H03", "1"), ("H03", "2")],
        ("none", "split", "total", "tcp"),
        strict=True,
    ):
        rows[case][rep]["first"]["tool"] = tool
    rows["H02"]["1"]["none"]["part"] = "after"
    rows["H03"]["2"]["tcp"]["side"] = "path"
    data = c.score(*inputs)
    for case, group in data["cases"].items():
        for rep, run in group["runs"].items():
            tool = rows[case][rep]["first"]["tool"]
            assert run["free"] == run[tool]
    diff = data["changes"]["free_to_split"]
    assert diff["paired"] == 8
    assert diff["joint"]["wrong_to_correct"] == 2
    assert diff["joint"]["undecided_to_correct"] == 1
    assert data["changes"]["tcp_to_split"]["joint"]["wrong_to_correct"] == 1
    assert data["decision"]["replacement_gains"] == [
        ["H02", "1"],
        ["H03", "1"],
        ["H03", "2"],
    ]
    assert data["tools"] == {"none": 1, "tcp": 1, "total": 5, "split": 1, "missing": 0}


def test_no_gain_when_either_primary_scene_has_no_increment(inputs):
    rows, _, _ = inputs
    for row in rows["H03"].values():
        row["total"]["part"] = "after"
    result = c.score(*inputs)
    assert result["cases"]["H02"]["gate"]["met"]
    assert not result["cases"]["H03"]["gate"]["met"]
    assert not result["decision"]["extra_value"]
    for row in rows["H02"].values():
        row["total"]["part"] = "before"
    decision = c.score(*inputs)["decision"]
    assert decision["rule_covers_gains"] is None
    assert decision["rule_covers_replacements"] is None
    assert not decision["auto_adopt"]


def test_direction_and_segment_errors_and_losing_cart_are_not_hidden(inputs):
    rows, _, _ = inputs
    rows["H02"]["1"]["split"].update(side="path", parallel="shippingservice")
    rows["H03"]["1"]["split"]["parallel"] = "none"
    rows["H03"]["2"]["first"]["parallel"] = "none"
    rows["H04"]["1"]["split"]["part"] = "undecided"
    rows["H04"]["2"]["split"]["part"] = "after"
    rows["H01"]["1"]["split"]["part"] = "before"
    result = c.score(*inputs)
    diff = result["changes"]["first_to_split"]
    assert diff["side"]["correct_to_wrong"] == 1
    assert diff["part"]["correct_to_wrong"] == 1
    assert diff["part"]["correct_to_undecided"] == 1
    assert diff["cart"] == {"kept": 5, "lost": 2, "added": 1, "missing": 0}
    assert diff["new_targets"] == {"shippingservice": 1}
    assert result["cases"]["H01"]["arms"]["split"]["joint"]["correct"] == 2
    assert not result["cases"]["H02"]["gate"]["met"]
    assert ["H02", "1", "side"] in diff["lost_items"]
    assert ["H04", "1", "part"] in diff["lost_items"]
    assert ["H03", "1", "cart"] in result["decision"]["losses"]["first_to_split"]
    assert not result["decision"]["extra_value"]


def test_missing_receipts_are_not_replaced_or_scored_as_recoveries(inputs):
    rows, pages, _ = inputs
    rows["H03"]["1"] = dict.fromkeys(("first", *c.TOOLS))
    rows["H02"]["2"]["total"] = None
    rows["H01"]["2"]["split"] = None
    pages["H01"] = {"timing": None, "route": None}
    result = c.score(*inputs)
    assert result["tools"]["missing"] == 1
    assert result["arms"]["free"]["joint"]["missing"] == 2
    assert result["decision"]["unmeasured_free"] == [
        ["H02", "2", "total"],
        ["H03", "1", None],
    ]
    assert result["rules"]["split"]["joint"]["missing"] == 1
    assert result["rules"]["tcp"]["side"]["undecided"] == 1
    assert result["arms"]["split"]["part"]["na"] == 2
    diff = result["changes"]["total_to_split"]
    assert diff["paired"] == 5 and diff["joint"]["correct_to_missing"] == 1
    assert diff["cart"]["missing"] == 1 and diff["cart"]["lost"] == 0
    assert result["decision"]["gains"] == [["H02", "1"], ["H03", "2"]]
    assert not result["decision"]["extra_value"]
    assert not result["decision"]["consider_validation"]


@pytest.mark.parametrize(
    ("times", "selected"),
    [
        (timing(150, 20, 20), "undecided"),
        (timing(150.001, 20, 20), "before"),
        (timing(300, 20.001, 20), "undecided"),
        (timing(190, 20, 193), "undecided"),
        (timing(5, 152, 12), "catalog"),
        (timing(0, 0, 200, n=30), "after"),
        (timing(n=29), None),
        (timing(n=0), None),
        (None, None),
    ],
)
def test_rule_thresholds_and_insufficient_receipts(times, selected):
    assert c._segment(times) == selected


def test_uncovered_gains_and_additional_attention(inputs):
    rows, pages, _ = inputs
    pages["H02"]["timing"] = timing(145, 4, 10)
    pages["H03"]["route"] = ["cartservice", "service"]
    result = c.score(*inputs)
    assert result["cases"]["H03"]["rules"]["tcp"]["side"] == "undecided"
    assert result["decision"]["rule_covers_gains"] is False
    assert result["decision"]["consider_validation"]
    rows["H04"]["1"]["split"]["parallel"] = "none"
    decision = c.score(*inputs)["decision"]
    assert decision["extra_value"] and not decision["consider_validation"]


@pytest.mark.parametrize(
    "change",
    ["missing_case", "rep", "arm", "side", "part", "parallel", "tool", "n", "route"],
)
def test_reject_invalid_slots_and_measurements(inputs, change):
    rows, pages, _ = inputs
    entry = rows["H01"]["1"]
    if change == "missing_case":
        del rows["H02"]
    elif change == "rep":
        rows["H04"]["3"] = entry
    elif change == "arm":
        del entry["tcp"]
    elif change == "n":
        pages["H03"]["timing"]["before"]["n"] = 32
    elif change == "route":
        pages["H03"]["route"] = [c.fixture.NAME, "network"]
    else:
        entry["split"][change] = "invalid"
    with pytest.raises(ValueError):
        c.score(*inputs)
