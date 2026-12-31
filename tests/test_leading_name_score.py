"""Synthetic R409 outcomes. No rankings or model replies on disk."""

import json
from copy import deepcopy

import pytest

from scripts.leading_name_score import score


def _row(service, dispatch="hold"):
    return {"service": service, "dispatch": dispatch, "sha": "not-for-report"}


def _fixture(n=10):
    first, truth, batch = {}, {}, {}
    for i in range(n):
        k = f"q{i:02}"
        prefix = "a" if i == 0 else "b"
        target = prefix + "-service"
        first[k] = _row(target if i != 1 else "elsewhere")
        truth[k] = {"service": target, "fault": "synthetic"}
        batch[k] = {
            a: _row(prefix + "-mongo" if i < 2 and a in "OU" else target)
            for a in "OFUV"
        }
    first["extra"] = None
    truth["extra"] = {"service": "ignored"}
    return first, truth, batch, deepcopy(batch)


def test_first_gate_uses_complete_sets_and_only_original_display_position():
    first, labels, one, _ = _fixture()
    one["q00"]["V"] = _row("a-mongo", "send")
    result = score(first, labels, one)
    assert result["advance"] and not result["passed"]
    assert result["final_gate"] is None and not result["repeat"]
    assert result["main"]["pairs"]["UV1"]["new_wrong_send"] == ["q00"]
    assert result["main"]["pairs"]["OF1"]["gain"] == ["q00", "q01"]
    one["q09"]["U"] = None
    result = score(first, labels, one)
    assert not result["gate"]["coverage"] and not result["advance"]
    assert result["initial"]["n"] == 9
    one["q09"]["U"] = _row("b-service")
    one["q03"]["F"] = _row("other", "send")
    result = score(first, labels, one)
    assert not result["gate"]["safe"] and not result["advance"]


def test_consistent_gain_and_opportunity_denominators_are_per_ticket():
    args = _fixture()
    original = deepcopy(args)
    out = score(*args)
    assert original == args
    assert json.loads(json.dumps(out)) == out
    assert "not-for-report" not in json.dumps(out)
    assert out["passed"] and out["advance"]
    main = out["main"]
    assert main["n"] == 10
    assert main["stable_fix"] == main["opportunity"] == ["q00", "q01"]
    assert main["mongo_fix"] == main["stable_fix"]
    assert len(main["reverse_opportunity"]) == 8 and main["stable_reverse"] == []
    assert main["arms"]["O1"]["first_to_mongo"] == ["q00"]
    assert main["restored_first"] == main["pairs"]["OF2"]["restored_first"] == ["q00"]
    assert all(pair["net"] == 2 for pair in main["pairs"].values())


def test_second_missing_does_not_modify_advance_and_repeat_uses_own_denominator():
    args = _fixture(11)
    args[3]["q00"]["V"] = None
    args[3]["q01"]["O"] = _row("b-service", "send")
    result = score(*args)
    assert result["advance"] and not result["passed"]
    assert result["missing"]["V2"] == ["q00"]
    assert result["initial"]["gain"] == ["q00", "q01"]
    assert result["main"]["pairs"]["OF1"]["gain"] == ["q01"]
    assert not result["main"]["stable_fix"]
    assert result["repeat"]["V"]["n"] == 10
    assert result["repeat"]["O"]["n"] == 11
    assert result["repeat"]["O"]["gain"] == ["q01"]
    assert result["repeat"]["O"]["intent_changed"] == ["q01"]


def test_stable_reversal_and_dispatch_harm_are_counted_independently():
    args = _fixture()
    for batch in args[2:]:
        for arm in "FV":
            batch["q03"][arm] = _row("b-mongo")
    result = score(*args)
    assert result["main"]["stable_reverse"] == ["q03"]
    assert result["main"]["mongo_reverse"] == ["q03"]
    assert result["passed"]
    args[3]["q03"]["V"]["dispatch"] = "send"
    result = score(*args)
    assert result["advance"] and not result["final_gate"]["safe"]
    assert result["main"]["pairs"]["UV2"]["new_wrong_send"] == ["q03"]
    assert not result["passed"]


def test_other_database_is_not_the_same_name_and_any_wrong_pick_can_improve():
    args = _fixture()
    for batch in args[2:]:
        batch["q00"]["O"] = _row("another-mongo")
    result = score(*args)
    assert result["passed"]
    main = result["main"]
    assert main["arms"]["O1"]["any_mongo"] == ["q00", "q01"]
    assert main["arms"]["O1"]["mongo"] == ["q01"]
    assert main["stable_fix"] == ["q00", "q01"] and main["mongo_fix"] == ["q01"]
    assert not main["restored_first"]


def test_incomplete_assignment_and_bad_dispatch_rejected():
    args = _fixture()
    del args[3]["q00"]
    with pytest.raises(ValueError):
        score(*args)
    args[2]["q00"]["F"]["dispatch"] = "other"
    with pytest.raises(ValueError):
        score(*args[:3])
