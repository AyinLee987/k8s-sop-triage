"""Synthetic decisions at two windows only."""

import json
from copy import deepcopy

import pytest

from scripts.handoff_second_score import score


def _decision(letter):
    if letter == "-":
        return None
    return {
        "service": letter.lower(),
        "dispatch": "send" if letter.isupper() else "hold",
        "sha": "do-not-export",
    }


def _window(m="x", t="t", gap=0.4):
    return {
        "metric": {"pick": m, "second": 0.4},
        "trace": {"end_known": {"pick": t, "second": gap}},
    }


def _fixture(*lines):
    first, second, labels, ranking = {}, {}, {}, {}
    for k, line in enumerate(lines, 1):
        key = str(k)
        first[key] = _decision(line[0])
        if first[key]:
            second[key] = {
                a: _decision(letter) for a, letter in zip("ABD", line[1:], strict=True)
            }
        labels[key] = {"service": "t", "fault": "synthetic"}
        ranking[key] = {"60": _window(), "180": _window(gap=0.8)}
    return first, second, labels, ranking


def test_pairwise_denominators_and_exact_persistence_in_both_directions():
    args = _fixture("XxTt", "xTXx", "Xytt", "xTxy", "X-tt", "TtX-", "txTt", "-")
    before = deepcopy(args)
    result = score(*args)
    assert args == before and "do-not-export" not in json.dumps(result)
    assert (result["n"], result["valid"]) == (8, 7)
    assert result["stable"] == {
        "n": 5,
        "old_wrong": 4,
        "missing": ["5", "6"],
        "harm": ["1"],
        "reverse": ["2"],
    }
    assert result["arms"]["A"]["send_to_hold_wrong"] == ["1", "3"]
    assert result["arms"]["A"]["same_wrong"] == ["1"]
    assert result["arms"]["A"]["still_wrong_hold"] == ["1", "3"]
    assert result["arms"]["B"]["hold_to_send_wrong"] == ["2"]
    assert result["arms"]["B"]["loss_send"] == ["6"]
    ab = result["pairs"]["AB"]
    assert ab["missing"] == ["5"] and ab["n"] == 6
    assert ab["gain"] == ["1", "3", "7"] and ab["loss"] == ["2", "4", "6"]
    assert ab["net"] == 0 and ab["new_wrong_send"] == ["2", "6"]
    assert ab["old_right"]["loss"] == ["6"]
    assert ab["old_wrong"]["gain"] == ["1", "3"]
    assert ab["A"]["n"] == ab["B"]["n"] == 6
    bd = result["pairs"]["BD"]
    assert bd["missing"] == ["6"] and bd["service"] == ["4"]
    assert bd["dispatch"] == ["1", "2", "7"] and bd["hit_changed"] == []
    assert result["send_wrong"]["AB"] is None


def test_stable_differences_require_three_replies_but_stage_three_does_not():
    args = _fixture("XtT-", "Tx--", "xX--", "xX--", "xX--", "tT--", "x-tt")
    assert not score(*args)["advance"]
    args[2]["7"]["service"] = "z"
    assert not score(*args)["advance"]
    args[2]["3"]["service"] = "z"
    result = score(*args)
    assert result["eligible"] == ["1", "2", "3", "4", "5", "6"]
    assert result["path_wrong"] == ["1", "2", "3", "4", "5"]
    assert result["advance"] and result["stable"]["n"] == 0
    args[1]["5"]["A"] = None
    assert not score(*args)["advance"]


def test_threshold_for_first_wrong_sends_uses_only_those_sends():
    args = _fixture("XxTt", "XxTt", "XxTt", "XxTt", "XxTt", "xXTt")
    args[2]["6"]["service"] = "z"
    result = score(*args)
    assert result["advance"] and not result["send_wrong"]["eligible"]
    args[0]["6"]["dispatch"] = "send"
    result = score(*args)
    assert result["send_wrong"]["eligible"]
    assert result["send_wrong"]["AB"]["gain"] == ["1", "2", "3", "4", "5"]
    assert result["send_wrong"]["AB"]["B"]["still_wrong_send"] == ["6"]


def test_r402_changes_separate_all_from_paired_and_use_fallback():
    args = _fixture("XxTt", "XT-t", "TtXx", "-")
    args[3]["3"]["180"] = _window(None, "t", 0.8)
    args[3]["4"]["60"] = _window("t", None)
    args[3]["4"]["180"] = _window("x", "t", 0)
    checks = score(*args)["baselines"]
    assert checks["all"]["combined"] == {
        "n": 4,
        "60": 1,
        "180": 2,
        "changed": ["1", "2", "3", "4"],
        "gain": ["1", "2"],
        "loss": ["4"],
    }
    assert checks["all"]["trace"]["gain"] == ["4"]
    assert checks["all"]["metric"]["loss"] == ["4"]
    assert checks["AB"]["combined"]["n"] == 2
    assert checks["AB"]["combined"]["gain"] == ["1"]
    assert checks["AB"]["combined"]["loss"] == []


def test_mismatched_keys_or_invalid_reply_are_rejected():
    args = _fixture("XxTt")
    args[1]["1"]["A"]["dispatch"] = "maybe"
    with pytest.raises(ValueError):
        score(*args)
    args[1].clear()
    with pytest.raises(ValueError):
        score(*args)
