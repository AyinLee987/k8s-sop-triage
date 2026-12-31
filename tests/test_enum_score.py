from copy import deepcopy

import pytest

from scripts import enum_score as s


def answer(service="cart", *, dispatch="hold", votes=("cart", "cart"), claim=None):
    return {
        "service": service,
        "dispatch": dispatch,
        "mention": bool(claim),
        "claim": claim,
        "order": True,
        "votes": list(votes),
    }


def result(rows, issues=0):
    return s.score(rows, {k: {"service": "cart"} for k in rows}, issues)


@pytest.fixture
def good():
    rows = {k: {a: answer() for a in s.ARMS} for k in s.CASES}
    for k in ("q002", "q003"):
        for a in ("A1", "A2"):
            rows[k][a] = answer("web")
    return rows


def test_paired_gate_counts_tickets_once(good):
    saved = deepcopy(good)
    out = result(good)
    assert good == saved and out["advance"]
    assert (out["all"]["n"], out["known"]["n"], out["other"]["n"]) == (90, 9, 81)
    assert out["other"]["sign"]["positive_cases"] == ["q002", "q003"]
    assert out["other"]["sign"]["p_two_sided"] == 0.5
    assert out["known"]["sign"]["p_two_sided"] == 1
    for pair in out["all"]["rounds"].values():
        assert (pair["gain"], pair["loss"], pair["same"]) == (2, 0, 88)
        assert pair["net"] == 2 and pair["conflict_net"] == -2


@pytest.mark.parametrize("reply", [None, answer(None), answer(None, dispatch="send")])
def test_absent_or_invalid_is_a_loss_even_with_positive_net(good, reply):
    good["q004"]["B2"] = reply
    out = result(good)
    assert not out["advance"] and not out["gate"]["complete"]
    pair = out["all"]["rounds"]["2"]
    assert pair["loss_cases"] == ["q004"] and pair["net"] == 1
    item = out["all"]["sources"]["B2"]
    assert item["missing"] == int(reply is None)
    assert item["invalid"] == int(reply is not None)
    assert item["comparable"] == item["hits"] == 89 and not item["conflict"]
    assert item["invalid_send"] == item["wrong_send"] == pair["new_wrong_send"]


def test_wrong_send_cannot_be_offset_by_another_ticket(good):
    good["q002"]["A1"]["dispatch"] = "send"
    good["q004"]["B1"] = answer("web", dispatch="send")
    out = result(good)
    assert not out["advance"] and not out["gate"]["safe"]
    assert out["all"]["rounds"]["1"]["new_wrong_send_cases"] == ["q004"]
    assert out["all"]["sources"]["B1"]["wrong_send"] == 1
    assert out["all"]["sources"]["A1"]["wrong_send"] == 1


def test_signed_net_ties_and_known_exclusion(good):
    good["q003"]["A2"] = answer()
    good["q003"]["B2"] = answer("web")
    good["q001"]["A2"] = answer("web")
    out = result(good)
    assert out["gate"]["hits_up"] and out["gate"]["conflicts_down"]
    assert out["all"]["sign"]["positive"] == 2
    assert out["other"]["sign"]["positive_cases"] == ["q002"]
    assert out["other"]["sign"]["ties"] == 80
    assert not out["gate"]["other"] and not out["advance"]


def test_two_gains_must_also_outnumber_losses(good):
    good["q004"]["B1"] = answer("web")
    good["q005"]["B2"] = answer("web")
    out = result(good)
    assert out["gate"]["hits_up"] and out["other"]["sign"]["negative"] == 2
    assert not out["advance"] and not out["gate"]["other"]


def test_sign_uses_only_nonzero_ticket_differences(good):
    for i in range(4, 9):
        good[f"q{i:03}"]["A2"] = answer("web")
    good["q009"]["B1"] = answer("web")
    sign = result(good)["all"]["sign"]
    assert (sign["positive"], sign["negative"], sign["ties"]) == (7, 1, 82)
    assert sign["p_two_sided"] == 18 / 256


def test_only_agreed_explicit_choices_are_comparable(good):
    good["q002"]["A1"] = answer("web", claim="cart")
    good["q003"]["A1"] = answer("web", votes=("ads", "ads"))
    good["q004"]["A1"] = answer(votes=("ads", "ads"))
    good["q005"]["A1"] = answer(votes=("", ""))
    good["q006"]["A1"] = answer(votes=("", "cart"))
    good["q007"]["A1"] = answer(votes=(None, "cart"))
    out = result(good)
    assert out["gate"]["readers"] and out["advance"]
    arm = out["all"]["sources"]["A1"]
    assert arm["reader_missing"] == arm["silent"] == arm["split"] == 1
    assert arm["comparable"] == arm["explicit"] == 87
    assert arm["conflict_cases"] == ["q002", "q003", "q004"]
    assert arm["conflict_text_right"] == arm["conflict_field_right"] == 1
    assert arm["conflict_both_wrong"] == arm["rule_confirmed"] == 1


def test_reader_failures_or_zero_denominator_do_not_advance(good):
    assert not result(good, 1)["advance"]
    for entries in good.values():
        entries["B1"] = answer(votes=("", ""))
    out = result(good)
    assert out["gate"]["conflicts_down"]
    assert not out["gate"]["comparable"] and not out["advance"]


def test_both_rounds_must_improve_each_metric(good):
    for k in ("q002", "q003"):
        good[k]["A2"] = answer("web", votes=("web", "web"))
    out = result(good)
    assert out["gate"]["hits_up"] and not out["gate"]["conflicts_down"]
    for k in ("q002", "q003"):
        good[k]["A2"] = answer(votes=("web", "web"))
    out = result(good)
    assert not out["gate"]["hits_up"] and out["gate"]["conflicts_down"]


def test_partial_and_malformed_assignments(good):
    good.pop("q001")
    assert not result(good)["advance"]
    with pytest.raises(ValueError):
        result(good, -1)
    good["q002"].pop("B1")
    with pytest.raises(ValueError):
        result(good)
