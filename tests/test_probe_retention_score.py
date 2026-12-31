"""R356 synthetic repeated service selections."""

import json
from copy import deepcopy

import pytest

from scripts.probe_retention_score import evaluate


def case(c, e, late):
    return {
        a + i: list(names)
        for a, names in (("C", c), ("E", e), ("L", late))
        for i in ("1", "2")
    }


def losses(n):
    picks = {f"q{i}": case(["net"], ["net"], ["app"]) for i in range(n)}
    return picks, {k: {"net": "network"} for k in picks}


def test_confirmed_losses_and_simultaneous_corrections_are_not_offset():
    picks, truth = losses(2)
    picks["q0"] = case(["net"], ["net", "unrelated"], ["cpu", "app"])
    truth["q0"]["cpu"] = "cpu"
    old = deepcopy((picks, truth))
    out = evaluate(picks, truth)
    assert old == (picks, truth) and out == json.loads(json.dumps(out))
    assert out["advance"] and all(out["gate"].values())
    pair = out["pairs"]["E_L"]
    lost = pair["network"]["lost"]
    assert lost["n"] == lost["count"] == 2
    assert lost["items"] == lost["changed"] == [["q0", "net"], ["q1", "net"]]
    assert pair["other"]["found"]["changed"] == [["q0", "cpu"]]
    assert pair["true"]["lost"]["changed"] == lost["changed"]
    assert pair["extra"]["found"]["changed"] == [["q0", "app"], ["q1", "app"]]
    assert pair["extra"]["lost"]["changed"] == [["q0", "unrelated"]]


def test_empty_is_valid_but_a_missing_end_is_not_a_loss():
    picks, truth = losses(3)
    picks["q0"]["L1"] = picks["q0"]["L2"] = []
    picks["q1"]["L1"] = None
    picks["q2"]["L2"] = ["net"]
    out = evaluate(picks, truth)
    late = out["arms"]["L"]
    assert late["empty"] == 2 and late["invalid_items"] == [["q1", "L1"]]
    assert late["disagree_cases"] == ["q2"]
    pair = out["pairs"]["E_L"]
    assert pair["unpaired"] == ["q1"]
    assert pair["network"]["lost"]["items"] == [["q0", "net"], ["q2", "net"]]
    assert pair["network"]["lost"]["changed"] == [["q0", "net"]]
    assert pair["network"]["lost"]["split"] == [["q2", "net"]]
    assert pair["network"]["lost"]["rate"] == 0.5
    assert not out["advance"]


def test_early_disagreement_excludes_only_the_disputed_service():
    picks = {"q": case(["net", "cpu"], ["net", "cpu"], [])}
    picks["q"]["E2"] = ["net"]
    out = evaluate(picks, {"q": {"net": "network", "cpu": "cpu"}})
    pair = out["pairs"]["E_L"]
    assert pair["network"]["lost"]["count"] == 1
    assert pair["other"]["lost"]["n"] == pair["other"]["found"]["n"] == 0
    assert out["pairs"]["C_E"]["other"]["lost"]["split"] == [["q", "cpu"]]


def test_old_disagreement_or_missing_does_not_filter_primary_result():
    picks, truth = losses(3)
    picks["q1"]["C2"] = []
    picks["q2"]["C1"] = None
    out = evaluate(picks, truth)
    assert out["pairs"]["E_L"]["network"]["lost"]["count"] == 3
    assert out["pairs"]["CE_L"]["network"]["lost"]["cases"] == ["q0"]
    assert out["gate"]["above"] and not out["gate"]["confirmed"]
    assert not out["advance"]


def test_equal_rates_with_different_denominators_do_not_pass():
    picks, truth = losses(8)
    for i in range(2, 4):
        picks[f"q{i}"] = case(["net"], ["net"], ["net"])
    for i in range(4, 8):
        picks[f"q{i}"] = case(["net"], ["app"], ["net"])
    out = evaluate(picks, truth)
    assert out["pairs"]["E_L"]["network"]["lost"]["n"] == 4
    assert out["pairs"]["C_E"]["network"]["lost"]["n"] == 8
    assert out["pairs"]["E_L"]["network"]["found"]["count"] == 4
    assert out["gate"] == {"two_cases": True, "confirmed": True, "above": False}
    assert not out["advance"]


def test_two_objects_on_one_ticket_do_not_pass_and_order_is_irrelevant():
    picks = {"q": case(["n1", "n2"], ["n1", "n2"], [])}
    picks["q"]["C2"].reverse()
    out = evaluate(picks, {"q": {"n1": "network", "n2": "network"}})
    assert out["arms"]["C"]["exact"] == 1 and not out["arms"]["C"]["disagree"]
    assert out["pairs"]["E_L"]["network"]["lost"]["count"] == 2
    assert not out["advance"]


def test_zero_reference_and_invalid_slots():
    picks, truth = losses(2)
    for row in picks.values():
        row["C1"] = row["C2"] = []
    out = evaluate(picks, truth)
    assert out["pairs"]["C_E"]["network"]["lost"]["rate"] is None
    assert not out["gate"]["above"]
    picks["q0"].pop("C1")
    with pytest.raises(ValueError):
        evaluate(picks, truth)
