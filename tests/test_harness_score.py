"""Synthetic action rows only. No archive access or model calls."""

import json

import pytest

from triage.harness_score import score


def _rows():
    actions = {
        "FL10-r3": (0, 2, 2, 2),
        "FL04-r2": (0, 0, 0, 2),
        "FL10-r1": (0, 0, 0, 0),
    }
    return [
        {
            "case": case,
            "arm": arm,
            "move": move,
            "rep": rep,
            "tokens": 12,
            "seconds": 1.5,
        }
        for case, moves in actions.items()
        for arm, move in zip(
            ("original", "rule", "plain", "candidate"), moves, strict=True
        )
        for rep in (1, 2)
    ]


def _find(rows, case="FL04-r2", arm="candidate", rep=1):
    return next(r for r in rows if (r["case"], r["arm"], r["rep"]) == (case, arm, rep))


def test_family_weighting_and_independent_order():
    rows = _rows()
    result = score(rows)
    assert score(list(reversed(rows))) == json.loads(
        json.dumps(result, allow_nan=False)
    )
    assert result["accepted"] and not result["reasons"]
    base = result["arms"]["base"]
    assert base["correct"] == 4 and base["total"] == 6
    assert base["by_family"] == {"FL04": 0, "FL10": 1}
    assert base["macro"] == 0.5 and base["both_correct"] == 2
    assert base["tokens_per_correct"] == 18 and base["seconds_per_correct"] == 2.25
    assert result["arms"]["original"]["macro"] == 0.25
    assert result["arms"]["candidate"]["both_correct"] == 3
    pairs = result["pairs"]["rule"]
    assert pairs["macro_delta"] == 0.5
    assert (
        pairs["changed"] == pairs["net"] == pairs["by_family"]["FL04"]["changed"] == 2
    )
    assert pairs["by_family"]["FL10"]["unchanged"] == 4


@pytest.mark.parametrize(
    ("case", "move"), [("FL04-r2", 3), ("FL04-r2", 1), ("FL10-r1", 1)]
)
def test_true_cause_veto_even_when_net_positive(case, move):
    rows = _rows()
    _find(rows, case)["move"] = move
    result = score(rows)
    assert result["pairs"]["base"]["net"] > 0
    assert result["arms"]["candidate"]["wrong_move"] == 1
    assert not result["accepted"] and "removed_true_cause" in result["reasons"]


def test_pairing_separates_hurt_from_unchanged_and_missed_extra():
    rows = _rows()
    _find(rows, "FL10-r3", rep=2)["move"] = 0
    result = score(rows)
    pair = result["pairs"]["base"]
    assert (pair["changed"], pair["hurt"], pair["unchanged"], pair["net"]) == (
        2,
        1,
        3,
        1,
    )
    assert result["arms"]["candidate"]["wrong_move"] == 0
    assert result["arms"]["candidate"]["by_family"]["FL10"] == 0.75
    assert not result["accepted"] and "incorrect_candidate" in result["reasons"]


@pytest.mark.parametrize("arm", ["plain", "rule"])
def test_tie_with_either_control_blocks(arm):
    rows = _rows()
    for rep in (1, 2):
        _find(rows, arm=arm, rep=rep)["move"] = 2
    result = score(rows)
    assert not result["accepted"]
    assert result["reasons"] == ["no_gain_over_" + ("base" if arm == "plain" else arm)]


def test_missing_cannot_count_as_preserving_truth_or_free_execution():
    rows = _rows()
    _find(rows, "FL10-r1")["move"] = None
    rows.remove(_find(rows, arm="rule"))
    result = score(rows)
    assert not result["accepted"] and result["reasons"] == ["missing"]
    assert result["pairs"]["rule"]["missing"] == 2
    assert result["arms"]["rule"]["tokens"] is None
    candidate = result["arms"]["candidate"]
    assert candidate["by_case"]["FL10-r1"] == 0.5
    assert candidate["missing"] == 1 and candidate["wrong"] == 0
    assert candidate["tokens_per_correct"] == 72 / 5
    assert score([])["arms"]["candidate"]["tokens_per_correct"] is None


def test_duplicate_alias_cannot_replace_a_repetition():
    rows = _rows()
    rows.append(dict(_find(rows, arm="plain"), arm="base"))
    with pytest.raises(ValueError, match="duplicate"):
        score(rows)


@pytest.mark.parametrize(
    "bad",
    [
        {"case": "FL09-r2"},
        {"arm": "editor"},
        {"rep": True},
        {"rep": 3},
        {"move": False},
        {"move": -1},
        {"move": 4},
        {"tokens": -1},
        {"tokens": 0.5},
        {"seconds": float("nan")},
    ],
)
def test_malformed_inputs_are_not_scored(bad):
    rows = _rows()
    _find(rows).update(bad)
    with pytest.raises(ValueError):
        score(rows)
