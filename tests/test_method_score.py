"""R335 synthetic cases. None as an arm argument denotes a hold."""

import json
from copy import deepcopy
from itertools import combinations

import pytest

from scripts import method_score as m


def prediction(service, opportunity, *vetoes):
    pool = opportunity != "outside"
    return {
        "service": service,
        "basis": "opposite" if pool else "shared" if service else "no_control",
        "pool": pool,
        "opportunity": opportunity,
        "veto": {v: pool if v == "all" else v in vetoes for v in m.VETOES},
        "matched": [],
    }


def group(*services):
    return {
        arm: {
            "service": value or "a",
            "dispatch": "send" if value else "hold",
            "word": False,
        }
        for arm, value in zip(("first", *m.ARMS), ("b", *services), strict=True)
    }


@pytest.fixture
def sample():
    pred = {
        "x": prediction("b", "other", "same", "low", "exists", "any"),
        "y": prediction("a", "stable_only", "exists"),
        "z": prediction("a", "outside"),
        "w": prediction(None, "outside"),
    }
    rows = {
        "x": group("a", "a", "b", "c"),
        "y": group("b", None, "b", None),
        "z": group("b", "c", None, None),
        "w": group("a", "b", None, None),
    }
    return pred, dict.fromkeys(pred, "a"), rows


def test_advice_only_is_independent_of_dispatches(sample):
    pred, truth, _ = sample
    answer = m.score(pred, truth)
    assert json.loads(json.dumps(answer)) == answer
    assert answer["n"] == 4 and answer["pool"] == 2
    assert answer["opportunities"] == {
        "outside": 2,
        "absent": 0,
        "other": 1,
        "stable_only": 1,
    }
    methods = answer["methods"]
    assert set(methods) == {"keep", "none", "random", *m.VETOES}
    assert all(result["send"] is None for result in methods.values())
    assert methods["same"] == {
        "removed_wrong": 1,
        "lost_correct": 0,
        "kept_correct": 2,
        "kept_wrong": 0,
        "withdrawn": 1,
        "send": None,
    }
    assert methods["exists"]["lost_correct"] == 1
    assert methods["high"] == methods["keep"]
    assert methods["none"]["withdrawn"] == 3
    assert methods["all"]["withdrawn"] == 2


def test_withdrawal_compares_with_full_adoption_on_sends_only(sample):
    original = deepcopy(sample)
    methods = m.score(*sample)["methods"]
    assert sample == original
    same = methods["same"]["send"]
    assert same["total"] == {
        "n": 10,
        "original_hits": 3,
        "hits": 7,
        "gain": 4,
        "loss": 0,
        "withdrawn": 4,
        "restored": 2,
        "forgone": 0,
        "still_wrong": 1,
        "unchanged": 1,
        "net": 2,
    }
    assert same["unique"]["n"] == 4
    assert same["unique"]["gain"] == 2
    assert same["unique"]["restored"] == same["unique"]["withdrawn"] == 1
    assert same["A1"]["restored"] == same["B1"]["restored"] == 1
    assert same["A2"]["unchanged"] == 1
    assert same["B2"]["still_wrong"] == 1
    assert same["B2"]["n"] == 1
    keep = methods["keep"]["send"]["total"]
    assert keep["gain"] == 4 and keep["loss"] == 2 and keep["net"] == 0
    none = methods["none"]["send"]["total"]
    assert none["forgone"] == 4 and none["restored"] == 2
    assert none["net"] == -2 and none["hits"] == none["original_hits"]
    for result in methods.values():
        for arm in (*m.ARMS, "total"):
            c = result["send"][arm]
            assert c["hits"] == c["original_hits"] + c["gain"] - c["loss"]
            assert c["hits"] == methods["keep"]["send"][arm]["hits"] + c["net"]
            assert c["withdrawn"] == sum(
                c[v] for v in ("restored", "forgone", "still_wrong", "unchanged")
            )


def test_uniform_ticket_lottery_matches_enumeration_not_independent_arm_draws(sample):
    pred, truth, rows = sample
    pred["u"] = prediction("a", "other", "same", "low", "high", "exists", "any")
    truth["u"] = "a"
    rows["u"] = group(None, None, None, None)
    random = m.score(pred, truth, rows)["methods"]["random"]
    assert random["withdrawn"] == 2
    assert random["send"]["unique"]["restored"] == pytest.approx(2 / 3)
    assert random["send"]["total"]["restored"] == pytest.approx(4 / 3)
    draws = []
    for selected in combinations(("x", "y", "u"), 2):
        for key in pred:
            pred[key]["veto"]["same"] = key in selected
        draws.append(m.score(pred, truth, rows)["methods"]["same"])
    for key in (*m.ADVICE, "withdrawn"):
        assert random[key] == pytest.approx(sum(x[key] for x in draws) / len(draws))
    for arm, outcome in random["send"].items():
        for key, value in outcome.items():
            assert value == pytest.approx(
                sum(x["send"][arm][key] for x in draws) / len(draws)
            )


def test_no_opportunity_preserves_all_tickets_and_keeps_outside_advice(sample):
    pred, truth, rows = (
        {k: v for k, v in obj.items() if k in ("z", "w")} for obj in sample
    )
    result = m.score(pred, truth, rows)
    assert result["n"] == 2 and result["pool"] == 0
    methods = result["methods"]
    assert methods["random"] == methods["keep"] == methods["same"]
    assert methods["keep"]["send"]["total"]["n"] == 4
    assert methods["none"]["send"]["total"]["forgone"] == 2


def test_invalid_universe_or_out_of_pool_veto_rejected(sample):
    pred, truth, rows = sample
    with pytest.raises(ValueError):
        m.score(pred, truth, {})
    pred["z"]["veto"]["same"] = True
    with pytest.raises(ValueError):
        m.score(pred, truth, rows)
