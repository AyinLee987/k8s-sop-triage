"""Synthetic R352 handoffs. No archived observations or labels."""

import json
from copy import deepcopy

import pytest

from scripts.liveness_score import RUNS, evaluate


@pytest.fixture
def sample():
    truths = {
        "FL01": {"cart": "cpu", "mail": "network"},
        "FV01": {"cart": "cpu", "ads": "network"},
        "FV02": {"catalog": "other"},
    }
    picks = {k: {r: list(t) for r in RUNS} for k, t in truths.items()}
    for k in ("FL01", "FV01"):
        for arm in ("A", "B"):
            picks[k][arm + "1"] = ["cart"]
            picks[k][arm + "2"] = ["cart"]
    rules = {
        "FL01": {"failed": ["mail", "mail"], "slow": ["mail", "ads"]},
        "FV01": {"failed": [], "slow": ["ads"]},
        "FV02": {"failed": [], "slow": []},
    }
    return picks, truths, rules


def test_exact_sets_require_both_faults_and_both_reads(sample):
    sample[0]["FL01"]["C1"].reverse()
    saved = deepcopy(sample)
    out = evaluate(*sample)
    assert out == json.loads(json.dumps(out)) and saved == sample
    assert out["advance"] and out["complete"]
    assert out["double"]["n"] == out["network"]["n"] == out["cpu"]["cpu_total"] == 2
    assert out["single"]["n"] == out["no_network"]["n"] == 1
    arms = out["all"]["arms"]
    assert arms["C"]["exact"] == 3 and arms["C"]["disagree"] == 0
    assert arms["C"]["cpu_hits"] == arms["B"]["cpu_hits"] == 2
    assert arms["A_plus_B"]["exact_cases"] == ["FL01", "FV02"]
    assert (
        arms["A_plus_C"]["exact_cases"]
        == arms["B_plus_C"]["exact_cases"]
        == ["FV01", "FV02"]
    )
    assert out["all"]["vs"]["B"]["recovered_items"] == [
        ["FL01", "mail"],
        ["FV01", "ads"],
    ]
    assert out["all"]["vs"]["B"]["runs"]["1"]["gained"] == [
        ["FL01", "mail"],
        ["FV01", "ads"],
    ]


def test_one_repeat_only_or_different_omissions_do_not_count_as_recovery(sample):
    picks, _, _ = sample
    picks["FV01"]["B1"] = ["ads"]
    out = evaluate(*sample)
    assert out["all"]["vs"]["B"]["gain"] == 2
    assert out["all"]["vs"]["B"]["recovered_cases"] == ["FL01"]
    assert not out["advance"]
    picks["FL01"]["C1"] = ["cart"]
    out = evaluate(*sample)
    assert out["double"]["arms"]["C"]["disagree"] == 1
    assert not out["double"]["vs"]["B"]["recovered_cases"]


def test_rule_tie_stops_even_when_c_has_two_recoveries(sample):
    picks, _, rules = sample
    rules["FL01"]["slow"] = ["mail"]
    picks["FV01"]["A1"] = []
    out = evaluate(*sample)
    assert out["all"]["gates"]["two_cases"]
    assert out["all"]["vs"]["B_plus_C"]["net"] == 0
    assert not out["advance"]


def test_compare_corresponding_runs_not_only_stable_sets(sample):
    picks, _, _ = sample
    picks["FL01"]["C2"] = ["mail"]
    picks["FV02"]["C1"] = ["catalog", "other"]
    result = evaluate(*sample)["all"]
    first, second = result["vs"]["B"]["runs"].values()
    assert first["added_extra"] == [["FV02", "other"]] and not second["added_extra"]
    assert second["lost_cpu"] == [["FL01", "cart"]] and not first["lost_cpu"]
    assert not result["arms"]["C"]["extra"]
    assert not result["gates"]["no_added_extra"] and not result["gates"]["no_lost_true"]
    assert result["vs"]["B"]["loss_cases"] == ["FV02"]


@pytest.mark.parametrize("slot", ["A1", "B2", "C1"])
def test_invalid_never_filled_or_counted_as_gain(sample, slot):
    picks, _, _ = sample
    picks["FL01"][slot] = None
    out = evaluate(*sample)
    assert not out["complete"] and not out["advance"]
    arms = out["all"]["arms"]
    assert arms[slot[0]]["invalid_cases"] == ["FL01"]
    if slot == "A1":
        assert arms["A_plus_B"]["invalid"] == 1
    for name, diff in out["all"]["vs"].items():
        if slot.startswith("C") or name.startswith(slot[0]):
            assert diff["unpaired"] == ["FL01"]
            assert "FL01" not in diff["gain_cases"] + diff["loss_cases"]


def test_abstention_and_simple_union_differ_from_missing(sample):
    picks, _, _ = sample
    picks["FL01"]["B1"] = []
    out = evaluate(*sample)
    assert out["complete"]
    assert out["all"]["arms"]["B"]["empty_cases"] == ["FL01"]
    assert out["all"]["arms"]["B_plus_C"]["empty_cases"] == ["FL01"]
    assert out["all"]["vs"]["B"]["recovered_cases"] == ["FL01", "FV01"]


def test_incomplete_inputs_are_rejected(sample):
    picks, truths, rules = sample
    with pytest.raises(ValueError):
        evaluate(picks, {}, rules)
    del picks["FL01"]["A1"]
    with pytest.raises(ValueError):
        evaluate(picks, truths, rules)
