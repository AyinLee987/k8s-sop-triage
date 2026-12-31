"""Synthetic decision patterns for the R422 paired comparison."""

import json
from copy import deepcopy

import pytest

from scripts.withdraw_wait_score import score


def _fixture():
    replies, labels = {}, {}
    for i in range(13):
        k = f"q{i:02}"
        target = "one" if i != 1 else "two"
        labels[k] = {"service": target, "fault": "delay" if i < 8 else "loss"}
        replies[k] = {
            a: {
                "service": target,
                "dispatch": "send" if i < 3 and a.startswith("F") else "hold",
                "sha": "private",
            }
            for a in ("F1", "W1", "F2", "W2")
        }
    return replies, labels


def test_only_delay_controls_direction_but_both_groups_are_reported():
    replies, labels = _fixture()
    for k in ("q08", "q09", "q10", "q11"):
        for arm in ("W1", "W2"):
            replies[k][arm]["dispatch"] = "send"
    orig = deepcopy(replies)
    result = score(replies, labels)
    assert replies == orig and "private" not in json.dumps(result)
    assert json.loads(json.dumps(result)) == result
    assert result["passed"]
    assert result["all"]["stable"] == ["q00", "q01", "q02"]
    assert len(result["all"]["reverse"]) == 4
    assert result["groups"]["delay"]["reverse"] == []
    assert result["groups"]["loss"]["arms"]["W2"]["send"] == 4
    assert result["groups"]["loss"]["arms"]["W2"]["hit"] == 5


def test_wrong_choice_held_counts_as_change_not_success():
    replies, labels = _fixture()
    replies["q01"]["W1"]["service"] = "one"
    result = score(replies, labels)
    main = result["groups"]["delay"]
    assert main["to_hold"] == ["q00", "q01", "q02"]
    assert main["stable"] == ["q00", "q02"] and main["with_error"] == ["q01"]
    assert main["pairs"]["1"]["loss_to_hold"] == ["q01"]
    assert main["arms"]["W1"]["wrong_hold"] == ["q01"]
    assert result["gate"]["safe"] and not result["gate"]["diverse"]
    assert not result["passed"]


def test_reverse_includes_inaccurate_choices_and_requires_strict_advantage():
    replies, labels = _fixture()
    for k in ("q03", "q04", "q05"):
        for a in ("W1", "W2"):
            replies[k][a]["dispatch"] = "send"
    replies["q05"]["F1"]["service"] = "wrong"
    result = score(replies, labels)
    assert result["all"]["reverse_correct"] == ["q03", "q04"]
    assert result["all"]["reverse"] == ["q03", "q04", "q05"]
    assert not result["gate"]["reverse"] and not result["passed"]


def test_repeat_wobble_counts_tickets_not_changed_runs():
    replies, labels = _fixture()
    for k in ("q03", "q04", "q08"):
        for a in ("W1", "F1"):
            replies[k][a]["dispatch"] = "send"
    result = score(replies, labels)
    assert result["all"]["wobble"] == ["q03", "q04", "q08"]
    assert result["groups"]["delay"]["wobble"] == ["q03", "q04"]
    assert result["passed"]
    replies["q05"]["W2"]["dispatch"] = "send"
    assert not score(replies, labels)["gate"]["wobble"]


def test_wrong_dispatch_on_loss_ticket_cannot_be_offset_elsewhere():
    replies, labels = _fixture()
    for k, arm in [("q08", "F2"), ("q09", "W2")]:
        replies[k][arm].update(service="other", dispatch="send")
    result = score(replies, labels)
    assert not result["gate"]["safe"] and not result["passed"]
    pair = result["all"]["pairs"]["2"]
    assert pair["new_wrong_send"] == ["q09"]
    assert pair["avoided_wrong_send"] == ["q08"]
    assert result["all"]["pairs"]["1"]["new_wrong_send"] == []


def test_missing_never_supplies_a_change_or_a_mistake():
    replies, labels = _fixture()
    replies["q02"]["F1"] = None
    result = score(replies, labels)
    assert not result["gate"]["complete"] and not result["passed"]
    assert result["all"]["complete"] == 12
    assert result["all"]["arms"]["F1"]["missing"] == ["q02"]
    assert result["all"]["arms"]["F1"]["wrong"] == []
    assert result["all"]["pairs"]["1"]["n"] == 12
    assert result["all"]["wobble"] == []
    assert result["all"]["to_hold"] == ["q00", "q01"]


def test_unmatched_keys_and_bad_dispatch_rejected():
    replies, labels = _fixture()
    replies["q00"]["W1"]["dispatch"] = "bad"
    with pytest.raises(ValueError):
        score(replies, labels)
    del replies["q00"]
    with pytest.raises(ValueError):
        score(replies, labels)
