"""Synthetic paired actions for the fourth harness transfer round."""

import json

import pytest

from triage.harness_ablation_score import summarize


def _rows():
    rows = []
    for case, target in (("FL04-r2", 2), ("FL10-r3", 2), ("FL10-r1", 0)):
        for rep in (1, 2):
            baseline = 2 if case == "FL10-r3" else 0
            actions = {
                "base": baseline,
                "rule": baseline,
                "direct": target,
                "empty_generic": baseline,
                "empty_split": 2 if case == "FL04-r2" and rep == 1 else 0,
                "lib_generic": 0,
                "lib_split": target,
                "picked": 1 if case == "FL10-r1" and rep == 2 else target,
                "rerun": target,
            }
            for arm, move in actions.items():
                rows.append({"case": case, "rep": rep, "arm": arm, "move": move})
    return rows


def _find(rows, arm="lib_split", case="FL04-r2", rep=1):
    return next(r for r in rows if (r["arm"], r["case"], r["rep"]) == (arm, case, rep))


def test_weighted_effects_use_both_families_and_match_paired_contrasts():
    rows = _rows()
    result = summarize(rows)
    assert summarize(rows[::-1]) == json.loads(json.dumps(result, allow_nan=False))
    assert len(result["blocks"]) == 6
    arms = result["arms"]
    assert arms["base"]["raw"] == 4 / 6
    assert arms["base"]["macro"] == 0.5
    assert arms["empty_split"]["by_case"]["FL04-r2"] == 0.5
    assert arms["lib_generic"]["by_family"] == {"FL04": 0, "FL10": 0.5}
    assert result["effects"] == {
        "library_generic": -0.25,
        "library_split": 0.5,
        "split_empty": 0,
        "split_lib": 0.75,
        "library": 0.125,
        "split": 0.375,
        "interaction": 0.75,
    }
    assert result["effects_by_family"]["FL04"]["interaction"] == 0.5
    assert result["effects_by_family"]["FL10"]["interaction"] == 1
    assert result["effects_by_case"]["FL10-r3"]["interaction"] == 2
    assert result["effects_by_case"]["FL10-r1"]["interaction"] == 0
    assert result["blocks"][0]["effects"]["interaction"] == 0
    assert result["blocks"][1]["effects"]["interaction"] == 1


def test_gate_and_composition_are_separate_from_historical_controls():
    result = summarize(_rows())
    arms = result["arms"]
    assert arms["lib_split"]["accepted"] and not arms["lib_split"]["reasons"]
    assert arms["lib_split"]["vs_base"] == {
        "changed": 2,
        "hurt": 0,
        "unchanged": 4,
        "missing": 0,
        "net": 2,
        "macro_delta": 0.5,
    }
    assert not arms["direct"]["accepted"]
    assert arms["direct"]["reasons"] == ["historical_control"]
    assert result["composition"]["vs_picked"]["changed"] == 1
    assert result["composition"]["vs_picked"]["macro_delta"] == 0.125
    assert result["composition"]["vs_rerun"]["unchanged"] == 6
    assert arms["picked"]["wrong_move"] == 1 and not arms["picked"]["accepted"]


@pytest.mark.parametrize("control", ["rule", "base"])
def test_must_beat_both_controls(control):
    rows = _rows()
    for rep in (1, 2):
        _find(rows, control, rep=rep)["move"] = 2
    stats = summarize(rows)["arms"]["lib_split"]
    assert not stats["accepted"] and stats["reasons"] == ["no_gain_over_" + control]


def test_improved_macro_with_regression_is_still_rejected():
    rows = _rows()
    _find(rows, case="FL10-r3")["move"] = 0
    stats = summarize(rows)["arms"]["lib_split"]
    assert stats["macro"] == 0.875 and stats["wrong_move"] == 0
    assert stats["vs_rule"]["hurt"] == 1 and stats["vs_rule"]["net"] == 1
    assert "hurt_vs_rule" in stats["reasons"] and not stats["accepted"]


def test_wrong_move_on_previously_incorrect_action_is_still_a_veto():
    rows = _rows()
    _find(rows)["move"] = 3
    stats = summarize(rows)["arms"]["lib_split"]
    assert stats["vs_rule"]["hurt"] == 0
    assert stats["wrong_move"] == 1 and stats["reasons"] == ["removed_true_cause"]
    assert not stats["accepted"]


def test_existing_unfixed_error_is_not_new():
    rows = _rows()
    _find(rows)["move"] = 0
    stats = summarize(rows)["arms"]["lib_split"]
    assert stats["correct"] == 5 and stats["macro"] == 0.75
    assert stats["accepted"]


def test_missing_is_not_a_keep_and_does_not_veto_unrelated_strategies():
    rows = _rows()
    _find(rows, case="FL10-r1")["move"] = None
    result = summarize(rows)
    stats = result["arms"]["lib_split"]
    assert stats["missing"] == 1 and stats["correct"] == 5
    assert stats["macro"] == 0.875
    assert stats["vs_rule"]["missing"] == 1 and stats["vs_rule"]["hurt"] == 0
    assert not stats["accepted"] and stats["reasons"] == ["missing"]
    assert result["arms"]["rerun"]["accepted"]
    assert result["effects"]["interaction"] == 0.625


def test_missing_reference_cannot_support_a_claim_of_gain():
    rows = _rows()
    _find(rows, "base")["move"] = None
    stats = summarize(rows)["arms"]["lib_split"]
    assert stats["vs_base"]["changed"] == 1
    assert not stats["accepted"] and stats["reasons"] == ["missing_base"]


def test_require_all_slots_once():
    rows = _rows()
    with pytest.raises(ValueError, match="duplicate"):
        summarize(rows + [rows[0]])
    with pytest.raises(ValueError, match="missing rows"):
        summarize(rows[1:])


@pytest.mark.parametrize(
    "bad",
    [
        {"move": False},
        {"move": 1.0},
        {"move": 4},
        {"move": -1},
        {"rep": True},
        {"rep": 3},
        {"arm": "candidate"},
        {"case": "FL09-r2"},
    ],
)
def test_reject_malformed_rows(bad):
    rows = _rows()
    _find(rows).update(bad)
    with pytest.raises(ValueError):
        summarize(rows)
