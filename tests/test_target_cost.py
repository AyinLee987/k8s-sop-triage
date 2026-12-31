from copy import deepcopy

import pytest

from scripts import target_cost as cost


def ticket(service, dispatch="send"):
    return {
        arm: {"service": service, "dispatch": dispatch, "word": False}
        for arm in ("first", *cost.ARMS)
    }


def test_all_outcomes_and_denominators():
    rows = {
        "a": ticket("cart", "hold"),
        "b": ticket("cart"),
        "c": ticket("web"),
        "d": ticket("cart"),
        "e": ticket("web"),
        "f": ticket("cart"),
        "g": ticket("web"),
        "h": ticket("web", "hold"),
    }
    truth = dict.fromkeys(rows, "cart")
    choices = {
        "a": "web",
        "b": "cart",
        "c": "web",
        "d": None,
        "e": "cart",
        "f": "web",
        "g": "other",
        "h": None,
    }
    saved = deepcopy(rows)
    out = cost.calculate(rows, truth, choices)
    assert rows == saved
    for arm in out["arms"].values():
        assert arm["n"] == 8 and arm["send"] == 6 and arm["hold"] == 2
        assert arm["covered"] == 5 and arm["changed"] == 3
        assert arm["agree"] == 2 and arm["uncovered"] == 1
        assert arm["gain"] == arm["loss"] == arm["still_wrong"] == 1
        assert arm["gain_cases"] == ["e"] and arm["loss_cases"] == ["f"]
        assert arm["original_hits"] == arm["hits"] == 3
        assert arm["all_original_hits"] == arm["all_hits"] == 4
    assert out["total"]["send"] == 24 and out["total"]["hold_hits"] == 4
    assert out["unique"]["hold"] == ["a", "h"]
    assert out["unique"]["changed"] == ["e", "f", "g"]
    assert out["unique"]["both"] == []


def test_two_services_required_and_one_loss_is_a_veto():
    rows = {k: ticket("web") for k in ("a", "b", "c")}
    truth = {"a": "cart", "b": "cart", "c": "mail"}
    choices = {"a": "cart", "b": "cart", "c": None}
    out = cost.calculate(rows, truth, choices)
    assert out["total"]["gain"] == 8 and not out["advance"]
    choices["c"] = "mail"
    rows["c"]["A1"]["dispatch"] = "hold"
    rows["c"]["B1"]["service"] = "mail"
    out = cost.calculate(rows, truth, choices)
    assert out["advance"] and out["unique"]["services"] == ["cart", "mail"]
    assert out["unique"]["gain"] == ["a", "b", "c"]
    assert out["unique"]["agree"] == out["unique"]["hold"] == ["c"]
    assert out["total"]["hits"] - out["total"]["original_hits"] == 10
    rows["b"]["B2"]["service"] = "cart"
    choices["b"] = "other"
    out = cost.calculate(rows, truth, choices)
    assert out["total"]["loss"] == 1 and not out["advance"]
    assert out["unique"]["loss"] == ["b"]
    assert out["unique"]["services"] == ["cart", "mail"]


def test_first_registration_is_excluded_even_if_it_would_lose():
    row = ticket("web", "hold")
    row["first"] = {"service": "cart", "dispatch": "send", "word": True}
    out = cost.calculate({"q": row}, {"q": "cart"}, {"q": "web"})
    assert out["total"]["send"] == out["total"]["loss"] == 0
    assert out["total"]["n"] == out["total"]["hold"] == 4
    assert not out["advance"]


def test_missing_mapping_is_distinct_from_unresolved_choice():
    rows = {"q": ticket("web")}
    truth = {"q": "web"}
    with pytest.raises(ValueError):
        cost.calculate(rows, truth, {})
    with pytest.raises(ValueError):
        cost.calculate(rows, truth, {"q": ""})
    assert cost.calculate(rows, truth, {"q": None})["total"]["uncovered"] == 4
    rows["q"].pop("A1")
    with pytest.raises(ValueError):
        cost.calculate(rows, truth, {"q": None})
