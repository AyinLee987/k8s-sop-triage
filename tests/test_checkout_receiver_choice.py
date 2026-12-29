"""Synthetic R166 windows only. No live probes or checkout calls."""

import json
from copy import deepcopy

import pytest

from scripts import checkout_receiver_choice as choice


def durations(slow):
    return [100_000_000] * (12 - slow) + [100_000_001] * slow


def route(slow=12, over100="", only25=""):
    probes = {
        k: {
            "count": 5,
            "le": 1 if k in over100 else 4,
            "le25": 1 if k in over100 + only25 else 4,
        }
        for k in "DTPXQL"
    }
    return choice.judge(durations(slow), probes)


@pytest.fixture
def windows():
    return [
        {
            "A": route(
                10 if key in "LDT" else 2,
                key if key in "DT" else "",
                "L" if key == "L" else "",
            ),
            "B": route(12, "T" if key == "T" else "", "L" if key == "M" else ""),
        }
        for key in "-LMTD-DTML-"
    ]


@pytest.mark.parametrize(
    "slow, state",
    [(2, "fast"), (3, "undetermined"), (9, "undetermined"), (10, "slow")],
)
def test_only_slow_orders_trigger_a_choice(slow, state):
    d = route(slow, "Q")
    assert d["business"] == state and d["slow"] == slow
    for policy in choice.POLICIES:
        assert d[policy]["slow"] == ["Q"]
        assert d[policy]["choice"] == ("Q" if state == "slow" else None)


def test_policies_use_only_their_own_candidates_and_buckets():
    d = route(over100="X", only25="L")
    for key in ("five_100", "six_100", "five_25"):
        assert d[key] == {"choice": "X", "slow": ["X"], "undetermined": []}
    assert d["six_25"] == {"choice": None, "slow": ["X", "L"], "undetermined": []}


def test_intermediate_bucket_blocks_a_choice_only_when_visible():
    probes = route(over100="P")["probes"]
    probes["L"] = {"count": 4, "le": 4, "le25": 3}
    d = choice.judge(durations(10), probes)
    assert d["six_25"] == {"choice": None, "slow": ["P"], "undetermined": ["L"]}
    assert d["five_25"]["choice"] == d["six_100"]["choice"] == "P"
    probes["P"] = {"count": 4, "le": 1, "le25": 0}
    d = choice.judge(durations(10), probes)
    assert d["five_100"]["undetermined"] == ["P"]
    assert d["five_100"]["choice"] is None and d["five_25"]["choice"] == "P"


@pytest.mark.parametrize(
    "bad", [None, (1,) * 12, [0] * 11, [0] * 13, [True] * 12, [1.0] * 12, [-1] * 12]
)
def test_reject_invalid_order_durations(bad):
    with pytest.raises(ValueError):
        choice.judge(bad, route()["probes"])


@pytest.mark.parametrize(
    "patch",
    [
        {"count": 3, "le": 3, "le25": 3},
        {"count": 5.0},
        {"count": 2**53},
        {"le": 6},
        {"le": 3},
        {"le25": -1},
        {"le25": True},
        {"le25": None},
        {"target": "L"},
    ],
)
def test_reject_invalid_or_extra_probe_fields_even_when_orders_fast(patch):
    probes = route()["probes"]
    probes["L"].update(patch)
    with pytest.raises(ValueError):
        choice.judge(durations(0), probes)


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p["T"].pop("le25"),
        lambda p: p.pop("D"),
        lambda p: p.update(M=p.pop("L")),
        lambda p: p.update(side="B"),
    ],
)
def test_incomplete_or_labelled_input(change):
    probes = route()["probes"]
    change(probes)
    with pytest.raises(ValueError):
        choice.judge(durations(12), probes)


def test_decision_owns_its_evidence():
    business = durations(10)
    probes = route(12, "T")["probes"]
    d = choice.judge(business, probes)
    business.clear()
    probes["T"]["le"] = 5
    assert d == route(10, "T")


def test_four_conditions_and_all_routes_survive_json_roundtrip(windows):
    before = deepcopy(windows)
    result = choice.summarize(windows)
    assert windows == before
    assert choice.summarize(json.loads(json.dumps(windows))) == result
    assert json.loads(json.dumps(result)) == result
    assert result["passed"] and result["business_ok"] and result["choice_ok"]
    assert result["slow_windows"] == {"A": 6, "B": 11}
    assert result["business_mismatches"] == []
    for policy in ("five_100", "six_100", "five_25", "six_25"):
        score = result[policy]
        assert score["correct"] == (10 if policy == "six_25" else 6)
        assert score["multiple"] == score["wrong"] == score["undetermined"] == 0
        assert score["unlocated"] + score["correct"] == 17
        assert score["fast"] == 5
        targets = score["by_target"]
        assert targets["L"]["correct"] == (4 if policy == "six_25" else 0)
        assert targets["D"]["correct"] == 2
        assert targets["T"]["correct"] == 4
        assert targets["-"]["fast"] == 5 and targets["-"]["unlocated"] == 7
    assert result["six_25"]["by_route"]["A"]["correct"] == 6
    assert result["six_25"]["by_route"]["B"]["correct"] == 4


@pytest.mark.parametrize("index", [0, 1, 4, 5, 6, 9, 10])
def test_no_target_on_b_outside_local_checkout_and_shared_cart(windows, index):
    windows[index]["B"] = route(12, only25="D")
    result = choice.summarize(windows)
    assert result["business_ok"] and not result["choice_ok"] and not result["passed"]
    assert result["six_25"]["correct"] == 10
    assert result["six_25"]["by_target"]["-"]["wrong"] == 1


def test_multiple_and_unlocated_are_distinct_even_in_controls(windows):
    windows[4]["B"] = route(12, "D", "L")
    result = choice.summarize(windows)
    assert not result["passed"] and result["business_ok"]
    controls = result["six_25"]["by_target"]["-"]
    assert controls["multiple"] == 1 and controls["unlocated"] == 6
    assert controls["wrong"] == 0
    assert result["five_25"]["wrong"] == 1


@pytest.mark.parametrize("side,slow", [("A", 12), ("B", 2), ("B", 9)])
def test_business_mismatch_fails_even_when_every_target_was_found(windows, side, slow):
    windows[0][side] = route(slow)
    result = choice.summarize(windows)
    assert result["choice_ok"] and not result["business_ok"] and not result["passed"]
    assert result["business_mismatches"] == [
        {
            "stage": 1,
            "side": side,
            "expected": "fast" if side == "A" else "slow",
            "observed": windows[0][side]["business"],
        }
    ]


def test_unreproduced_slow_checkout_remains_in_the_denominator(windows):
    windows[2]["B"] = route(9, only25="L")
    result = choice.summarize(windows)
    assert (
        not result["passed"] and not result["choice_ok"] and not result["business_ok"]
    )
    assert result["six_25"]["by_target"]["L"]["undetermined"] == 1
    assert result["six_25"]["by_target"]["L"]["correct"] == 3


def test_missing_one_target_despite_slow_orders_fails(windows):
    windows[1]["A"] = route()
    result = choice.summarize(windows)
    assert result["business_ok"] and not result["choice_ok"] and not result["passed"]
    assert result["six_25"]["by_target"]["L"]["unlocated"] == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: rows.pop(),
        lambda rows: rows[0].pop("B"),
        lambda rows: rows[1].update(delay="L"),
        lambda rows: rows[2]["B"]["six_25"].update(choice=None),
        lambda rows: rows[3]["A"]["five_100"].update(slow=[]),
        lambda rows: rows[4]["A"].update(slow=10.0),
        lambda rows: rows[5].update(B=route(12, "P")),
    ],
)
def test_reject_missing_or_changed_decisions_and_conflicting_shared_probes(
    windows, change
):
    change(windows)
    with pytest.raises(ValueError):
        choice.summarize(windows)
