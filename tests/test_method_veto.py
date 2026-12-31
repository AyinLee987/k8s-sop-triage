"""R335 decisions on synthetic normalized operation aggregates only."""

import json
from collections import Counter

import pytest

from scripts.method_veto import decide

BASE = (1000, 800, 200)
SLOW = (51000, 800, 50200)
UP = (24000, 800, 23200)
METHOD = "shop.Inventory/Get"
TARGET = ("a", "b", METHOD, SLOW)
NEIGHBOR = ("b", "d", "shop.Bank/Other", BASE)


def _raw(*edges):
    groups = Counter()
    pairs = []
    for a, c, op, after, *opts in edges:
        before, count = opts if opts else (BASE, 30)
        for w, t in enumerate((before, after)):
            if t is None:
                continue
            groups[w, a, op] += count
            groups[w, c, op] += count
            pairs.append([w, a, c, op, count, *t, 0])
    return {"groups": [[*key, n] for key, n in groups.items()], "pairs": pairs}


def _result(*controls):
    return decide(_raw(TARGET, NEIGHBOR, *controls))


def test_same_receiver_same_method_keeps_traceable_medians_and_allows_negative_gaps():
    data = _raw(
        TARGET,
        NEIGHBOR,
        ("c", "b", METHOD, (26000, 6000, 19000), (1000, 3000, -2000), 35),
    )
    result = decide(data)
    assert result["pool"] and result["opportunity"] == "other"
    assert result["service"] == "a" and result["basis"] == "opposite"
    assert result["veto"] == dict.fromkeys(
        ("all", "exists", "any", "same", "low", "high"), True
    )
    assert result["matched"] == [
        {
            "edge": ["a", "b", METHOD],
            "control": ["c", "b", METHOD],
            "same": True,
            "state": "other",
            "n": [35, 35],
            "parent_us": [1000, 26000],
            "child_us": [3000, 6000],
            "gap_us": [-2000, 19000],
            "growth": {"low": True, "main": True, "high": True},
        }
    ]
    data["groups"].reverse()
    data["pairs"].reverse()
    assert json.dumps(decide(data)) == json.dumps(result)


@pytest.mark.parametrize(
    ("increase", "low", "main", "high"),
    [
        (5000, False, False, False),
        (5001, True, False, False),
        (10000, True, False, False),
        (10000.5, True, True, False),
        (20000, True, True, False),
        (20001, True, True, True),
    ],
)
def test_strict_parent_and_gap_changes(increase, low, main, high):
    row = _result(("c", "b", METHOD, (1000 + increase, 800, 200 + increase)))
    assert row["opportunity"] == ("other" if main else "stable_only")
    assert row["veto"] == {
        "all": True,
        "exists": True,
        "any": main,
        "same": main,
        "low": low,
        "high": high,
    }


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ((15000, 800, 14200), (30000, 800, 29200), True),
        ((15001, 800, 14200), (30000, 800, 29200), False),
        (BASE, (11000, 800, 25000), False),
        (BASE, (25000, 800, 10200), False),
        (BASE, (25000, 10800, 14200), True),
        (BASE, (25000, 10801, 14200), False),
        ((1000, 12000, -11000), (25000, 2000, 23000), True),
        ((1000, 12001, -11001), (25000, 2000, 23000), False),
        (BASE, (51000, 800, 21200), True),
    ],
)
def test_growth_requires_all_conditions_including_separate_gap_median(
    before, after, expected
):
    item = _result(("c", "b", METHOD, after, before, 30))
    assert item["veto"]["same"] is expected
    if after[0] == 51000:
        assert item["matched"][0]["state"] == "sides"
    if after[1] == 10801:
        assert not item["veto"]["high"]


def test_other_method_must_still_have_the_same_receiver_and_a_different_parent():
    other = "elsewhere.Inventory/Get"
    out = _result(
        ("a", "b", "shop.Inventory/Put", UP),
        ("c", "e", METHOD, UP),
        ("f", "b", other, UP),
    )
    assert out["opportunity"] == "absent"
    assert [x["control"] for x in out["matched"]] == [["f", "b", other]]
    assert out["veto"] == {
        "all": True,
        "exists": False,
        "any": True,
        "same": False,
        "low": False,
        "high": False,
    }


def test_mixed_controls_and_an_opposite_slow_direction_only_test_the_proposed_parent():
    out = _result(
        ("b", "a", "bank.Note/Back", SLOW),
        ("d", "a", "bank.Note/Back", UP),
        ("c", "b", METHOD, BASE),
        ("e", "b", METHOD, (24000, 12000, 12000)),
    )
    assert out["opportunity"] == "other" and out["veto"]["exists"]
    assert not out["veto"]["same"] and not out["veto"]["any"]
    assert [x["control"][0] for x in out["matched"]] == ["c", "e"]
    assert all(x["edge"] == list(TARGET[:3]) for x in out["matched"])


def test_secondary_slow_method_can_supply_the_only_matching_caller():
    out = _result(
        ("a", "b", "shop.Inventory/Put", SLOW), ("c", "b", "shop.Inventory/Put", UP)
    )
    assert out["veto"]["same"]
    assert [x["same"] for x in out["matched"]] == [False, True]


@pytest.mark.parametrize(
    ("edges", "basis", "service"),
    [
        ([], "no_slow_pair", None),
        ([TARGET], "no_control", None),
        ([TARGET, ("a", "d", "update", BASE)], "opposite", "b"),
        ([TARGET, NEIGHBOR, ("a", "e", "check", BASE)], "both_stable", None),
        ([TARGET, NEIGHBOR, ("a", "d", "update", SLOW)], "shared", "a"),
        ([TARGET, ("d", "e", "update", SLOW)], "conflict", None),
    ],
)
def test_outside_pool_keeps_r334_advice_and_never_vetoes(edges, basis, service):
    out = decide(_raw(*edges))
    assert (out["basis"], out["service"]) == (basis, service)
    assert not out["pool"] and out["opportunity"] == "outside"
    assert not any(out["veto"].values()) and out["matched"] == []


@pytest.mark.parametrize(
    "control", [("c", "b", METHOD, UP, BASE, 29), ("c", "b", METHOD, None)]
)
def test_sparse_and_unpaired_do_not_count_as_opportunities(control):
    out = _result(control)
    assert out["pool"] and out["opportunity"] == "absent"
    assert out["matched"] == [] and not out["veto"]["exists"]


@pytest.mark.parametrize(("available", "eligible"), [(40, True), (41, False)])
def test_each_caller_needs_coverage_in_both_windows(available, eligible):
    raw = _raw(TARGET, NEIGHBOR, ("c", "b", METHOD, UP, BASE, 32))
    next(g for g in raw["groups"] if g[0] == 0 and g[1] == "c")[3] = available
    out = decide(raw)
    assert out["pool"] and out["veto"]["exists"] is eligible
    assert out["veto"]["same"] is eligible
    assert len(out["matched"]) == int(eligible)
