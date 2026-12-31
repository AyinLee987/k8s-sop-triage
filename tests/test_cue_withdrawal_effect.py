"""Invented services and judgements only."""

import json
from copy import deepcopy

import pytest

from scripts.cue_withdrawal_effect import effects


def _mark(ok):
    return {
        "pick": "x" if ok else "other",
        "wrong": "first",
        "approve": "yes",
        "sha": "not-for-export",
    }


def _fixture(a="111100", b="100110", s="111110", c="100100"):
    page = {
        "first": {"service": "y", "dispatch": "hold"},
        "last": {"service": "x", "dispatch": "hold"},
        "cue": "y" if len(c) == 6 else "x",
        "conflict": len(c) == 6,
    }
    rows = {
        arm + str(i): _mark(flag == "1")
        for arm, bits in zip("ABSC", (a, b, s, c), strict=True)
        for i, flag in enumerate(bits, 1)
    }
    return (
        {"k": page},
        {"k": "x", "other": "x"},
        {"k": {"C1": _mark(False), "C2": _mark(True)}},
        {"k": {"C1": "hide_votes", "C2": "hide_votes"}},
        {"k": rows},
    )


def test_vote_removal_and_interaction_are_in_perfect_reply_counts():
    args = _fixture()
    original = deepcopy(args)
    result = effects(*args)
    assert args == original
    assert "not-for-export" not in json.dumps(result)
    assert result["identified"] == {"hide_votes": ["k"], "hide_start": []}
    assert (
        result["old_wrong"] == result["old_wrong_identified"] == result["matched"] == 1
    )
    row = result["cases"]["k"]
    assert row["matched"] == ["C1"]
    assert row["counts"]["S"] == {"valid": 6, "total": 5, "first": 2, "later": 3}
    assert row["contrasts"]["S-B"]["total"] == 2
    assert row["contrasts"]["A-C"]["total"] == 2
    assert row["interaction"] == {"valid": 6, "total": -2, "first": 0, "later": -2}


def test_startup_removal_requires_all_three_decisions_and_matches_the_same_old_row():
    args = _fixture(b="111111", s="111111")
    answers = args[-1]["k"]
    answers["S1"]["wrong"] = "neither"
    answers["S4"]["approve"] = "no"
    answers["S5"]["pick"] = "unknown"
    result = effects(*args)
    assert result["identified"]["hide_start"] == ["k"]
    assert result["matched"] == 0
    args[3]["k"]["C2"] = "hide_start"  # A good old answer does not count.
    assert effects(*args)["matched"] == 0
    args[3]["k"]["C1"] = "hide_start"
    assert effects(*args)["matched"] == 1


@pytest.mark.parametrize(
    "b,s,c",
    [
        ("110000", "111111", "000000"),  # early tie with other removal
        ("001111", "111111", "000000"),  # late tie with other removal
        ("000000", "111111", "110000"),  # early tie with complete input
        ("000000", "111111", "001111"),  # late tie with complete input
        ("000000", "111100", "000000"),  # only four successes
    ],
)
def test_pooled_improvement_alone_cannot_identify_a_cue(b, s, c):
    row = effects(*_fixture(b=b, s=s, c=c))["cases"]["k"]
    assert row["eligible"] and row["identified"] is None


def test_both_removals_effective_without_separation():
    result = effects(*_fixture(b="111111", s="111110"))
    assert result["both"] == ["k"]
    assert result["cases"]["k"]["identified"] is None
    assert result["old_wrong_identified"] == result["matched"] == 0


def test_missing_replay_does_not_count_as_a_loss_or_license_a_contrast():
    args = _fixture()
    args[-1]["k"]["B6"] = None
    result = effects(*args)
    assert result["incomplete"] == ["k"]
    row = result["cases"]["k"]
    assert not row["eligible"] and row["both"] is None and row["identified"] is None
    assert row["missing"] == ["B6"]
    assert row["contrasts"]["S-B"]["total"] is None
    assert row["interaction"] == {"valid": 5, "total": None, "first": 0, "later": None}
    assert row["contrasts"]["S-C"]["total"] == 3
    args = _fixture()
    args[-1]["k"]["A1"] = None
    args[3]["k"]["C1"] = None
    row = effects(*args)["cases"]["k"]
    assert row["identified"] == "hide_votes" and row["matched"] == []
    assert row["action_missing"] == ["C1"] and row["interaction"]["total"] is None


def test_nonconflict_pair_and_invalid_schedule():
    args = _fixture("00", "00", "11", "00")
    row = effects(*args)["cases"]["k"]
    assert not row["eligible"] and row["effective"] is None
    assert row["contrasts"]["S-C"] == {
        "valid": 2,
        "total": 2,
        "first": 2,
        "later": None,
    }
    args[-1]["k"]["C3"] = _mark(True)
    with pytest.raises(ValueError):
        effects(*args)
