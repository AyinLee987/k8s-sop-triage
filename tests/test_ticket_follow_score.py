"""R405 synthetic tickets only. Capitals send, lowercase holds, '-' is missing."""

import json
from copy import deepcopy

import pytest

from scripts.ticket_follow_score import score


def _reply(symbol):
    if symbol == "-":
        return None
    return {
        "service": symbol.lower(),
        "dispatch": "send" if symbol.isupper() else "hold",
        "sha": "unused",
    }


def _fixture(*lines):
    first, second, truth, emitter = {}, {}, {}, {}
    for i, line in enumerate(lines, 1):
        k = f"t{i}"
        target, old, *arms = line
        truth[k] = {"service": target, "fault": "synthetic"}
        first[k] = _reply(old)
        if arms:
            second[k] = {a: _reply(s) for a, s in zip("ABDM", arms, strict=True)}
            emitter[k] = "t"
    return first, second, truth, list("tuxy"), emitter


def test_hiding_passes_on_stable_harm_across_services_and_no_new_dispatch_error():
    args = _fixture("tXxTtX", "uxxUUX", "tXyTtX", "txTytt", "txTttX", "t-", "tT")
    original = deepcopy(args)
    result = score(*args)
    assert original == args and "unused" not in json.dumps(result)
    assert result["passed"] and result["advance"] and not result["first_send_eligible"]
    assert (result["n"], result["first_valid"], result["compared"]) == (7, 6, 5)
    assert result["stable"]["harm"] == ["t1", "t2"]
    assert result["stable"]["reverse"] == []
    assert result["arms"]["A"]["same_wrong"] == ["t1", "t2"]
    assert result["arms"]["A"]["changed_wrong"] == ["t3"]
    assert result["arms"]["A"]["send_to_hold"] == ["t1", "t3"]
    assert result["pairs"]["AB"]["gain"] == ["t1", "t2", "t3"]
    assert result["pairs"]["AB"]["loss"] == ["t4"]
    assert result["pairs"]["DB"]["loss"] == ["t4"]
    assert result["pairs"]["MB"]["gain"] == ["t1", "t2", "t3", "t5"]


def test_new_wrong_send_is_not_offset_by_another_ticket():
    args = _fixture("tXXttX", "uXXuuX", "tXxYxT", "tXtttt", "tXtttt")
    out = score(*args)
    assert out["pairs"]["AB"]["new_wrong_send"] == ["t3"]
    assert out["pairs"]["AB"]["avoided_wrong_send"] == ["t1", "t2"]
    assert not out["passed"] and not out["gate"]["no_new_wrong_send"]
    assert out["first_send_eligible"] and out["advance"]


def test_reverse_requires_both_repeats_to_reuse_first_wrong_service():
    args = _fixture("tXTxxt", "uXUxyu", "tXxTtT", "uXuX-u", "tTxTtt")
    out = score(*args)
    assert out["stable"]["harm"] == ["t3"]
    assert out["stable"]["reverse"] == ["t1"]
    assert out["stable"]["AB_loss"] == ["t1", "t2"]
    assert out["stable"]["DB_loss"] == []
    assert not out["gate"]["within_repeat"]
    assert not out["gate"]["more_harm"]
    assert out["arms"]["A"]["loss"] == ["t5"]
    assert out["pairs"]["AB"]["loss"] == ["t1", "t2", "t4"]


def test_each_pair_has_its_own_denominator_and_only_a_is_required_to_progress():
    args = _fixture("tXt---", "uXx-uU", "tXTt-T", "tTXtT-", "tXx-tx", "tX-TXx")
    args[4]["t3"] = None
    out = score(*args)
    assert out["pairs"]["AB"]["n"] == 2
    assert out["pairs"]["DB"]["n"] == 2
    assert out["pairs"]["MB"]["n"] == 2
    assert out["pairs"]["DB"]["gain"] == ["t6"]
    assert out["pairs"]["MB"]["gain"] == ["t6"]
    assert out["pairs"]["AB"]["A"]["n"] == out["pairs"]["AB"]["B"]["n"] == 2
    assert out["stable"]["n"] == 1
    assert out["advance"]
    assert out["eligible"] == out["path_wrong"] == ["t1", "t2", "t3", "t4", "t5"]
    assert out["arms"]["A"]["loss_send"] == ["t4"]
    assert out["emitter"]["n"] == 5 and out["emitter"]["paired"] == 2
    assert out["emitter"]["missing"] == ["t3"]
    assert out["emitter"]["gain"] == out["emitter"]["loss"] == []


def test_unselectable_cause_stays_in_results_but_cannot_open_next_stage():
    args = _fixture("tXXttt", "uXXuuu", "tXXttt", "tXXttt", "zXXttt")
    out = score(*args)
    assert out["outside"] == ["t5"]
    assert len(out["path_wrong"]) == len(out["eligible"]) == 5
    assert len(out["selectable_wrong"]) == 4
    assert not out["advance"] and not out["gate"]["ready"]
    assert out["emitter"]["gain"] == ["t2"]
    assert out["arms"]["B"]["still_wrong_hold"] == ["t5"]
    args[2]["t5"]["service"] = "t"
    args[2]["t2"]["service"] = "t"
    assert not score(*args)["advance"]


def test_reject_follow_up_when_first_was_missing_or_candidate_invalid():
    args = _fixture("t-tttt")
    with pytest.raises(ValueError):
        score(*args)
    args[0]["t1"] = _reply("z")
    with pytest.raises(ValueError):
        score(*args)
