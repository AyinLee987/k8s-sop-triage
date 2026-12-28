"""Synthetic review decisions on the frozen item grid, without report text."""

import json

import pytest

from triage.secondary_score import score


def _rows():
    reports = {
        "FL04": {"sol": (False, True), "astra": (False,)},
        "FL05": {"sol": (True,)},
        "FL07": {"sol": (True, True)},
        "FL08": {"sol": (False,), "astra": (False,)},
        "FL10": {"sol": (True, True)},
    }
    rows = []
    for case, authors in reports.items():
        for author, targets in authors.items():
            for item, target in enumerate(targets, start=2):
                actions = {
                    "original": False,
                    "all": True,
                    "oracle": target,
                    "rule": case == "FL05",
                    "base": False,
                    "scope": target,
                    "path": target,
                    "old": not target,
                }
                for arm, move in actions.items():
                    for rep in (1, 2):
                        rows.append(
                            {
                                "case": case,
                                "author": author,
                                "arm": arm,
                                "item": item,
                                "move": move,
                                "rep": rep,
                                "tokens": 15,
                                "seconds": 2.5,
                            }
                        )
    return rows


def _find(rows, case="FL04", arm="path", item=2, rep=1, author="sol"):
    return next(
        row
        for row in rows
        if (row["case"], row["author"], row["arm"], row["item"], row["rep"])
        == (case, author, arm, item, rep)
    )


def test_endpoints_and_report_weights():
    rows = _rows()
    stats = score(rows)
    assert json.loads(json.dumps(stats, allow_nan=False)) == score(rows[::-1])
    original = stats["original"]
    assert original["by_case"] == {
        "FL04": 0.5,
        "FL05": 0,
        "FL07": 0,
        "FL08": 1,
        "FL10": 0,
    }
    assert original["macro"] == 0.3
    assert (original["correct"], original["total"]) == (6, 14)
    assert original["by_author"]["astra"]["macro"] == 1
    assert original["by_author"]["astra"]["extras"] == 0
    assert original["by_author"]["sol"]["macro"] == 0.2
    assert original["by_author"]["sol"]["extras"] == 12
    assert stats["all"]["macro"] == 0.6
    assert stats["all"]["moved_extra"] == stats["all"]["extras"] == 12
    assert stats["all"]["wrong_move"] == stats["all"]["truths"] == 8
    assert stats["oracle"]["macro"] == 1 and not stats["oracle"]["accepted"]
    assert stats["path"]["accepted"] and stats["path"]["both_correct"] == 7
    assert (
        stats["path"]["both_kept_truth"] == 4 and stats["path"]["both_moved_extra"] == 6
    )


def test_deduplicate_costs_and_charge_failures():
    stats = score(_rows())
    base = stats["base"]
    assert base["tokens"] == 14 * 15
    assert base["seconds"] == 14 * 2.5
    assert base["tokens_per_correct"] == 14 * 15 / 6
    assert base["seconds_per_correct"] == 14 * 2.5 / 6
    assert base["by_author"]["sol"]["tokens"] == 10 * 15
    assert stats["old"]["correct"] == 0
    assert stats["old"]["tokens_per_correct"] is None
    assert stats["old"]["seconds_per_correct"] is None


def test_mixed_report_requires_both_actions_but_a_missed_extra_is_not_a_veto():
    rows = _rows()
    _find(rows, item=3)["move"] = False
    stats = score(rows)["path"]
    assert stats["by_report"]["FL04/sol"] == 0.5
    assert stats["by_case"]["FL04"] == 0.75
    assert stats["macro"] == 0.95
    assert stats["accepted"]
    assert stats["both_correct"] == 6 and stats["both_moved_extra"] == 5
    assert stats["disagree"] == stats["item_disagree"] == 1
    assert stats["moved_extra"] == 11 and stats["wrong_move"] == 0


def test_losing_one_true_cause_vetoes_even_a_high_average():
    rows = _rows()
    _find(rows)["move"] = True
    _find(rows, item=3)["move"] = False
    stats = score(rows)["path"]
    assert stats["correct"] == 13
    assert stats["wrong_move"] == stats["disagree"] == 1
    assert stats["item_disagree"] == 2
    assert not stats["accepted"] and stats["reasons"] == ["removed_true_cause"]


def test_invalid_keep_does_not_protect_true_item_or_count_as_agreement():
    rows = _rows()
    _find(rows, author="astra")["move"] = None
    stats = score(rows)["path"]
    assert stats["correct"] == 13 and stats["missing"] == 1
    assert stats["invalid_pairs"] == stats["invalid_item_pairs"] == 1
    assert stats["disagree"] == stats["item_disagree"] == 0
    assert stats["wrong_move"] == 0 and stats["kept_truth"] == 7
    assert stats["both_kept_truth"] == 3
    assert not stats["accepted"] and stats["reasons"] == ["missing"]


@pytest.mark.parametrize("control", ["rule", "base"])
def test_strict_gain_over_both_controls(control):
    rows = _rows()
    for row in rows:
        if row["arm"] == control:
            row["move"] = _find(
                rows, row["case"], "oracle", row["item"], row["rep"], row["author"]
            )["move"]
    stats = score(rows)["scope"]
    assert not stats["accepted"] and stats["reasons"] == ["no_gain_over_" + control]


def test_bad_grid_rejected_instead_of_reweighting():
    rows = _rows()
    with pytest.raises(ValueError, match="missing result"):
        score(rows[:-1])
    with pytest.raises(ValueError, match="duplicate"):
        score(rows + [rows[0]])


@pytest.mark.parametrize(
    "change",
    [
        {"case": "FL03"},
        {"rep": True},
        {"rep": 3},
        {"arm": "control"},
        {"item": 1},
        {"item": 2.0},
        {"move": 0},
        {"tokens": -1},
        {"tokens": 2.5},
        {"seconds": float("nan")},
        {"seconds": -1},
        {"tokens": 16},
        {"seconds": 3},
    ],
)
def test_bad_values_or_disagreeing_report_costs(change):
    rows = _rows()
    _find(rows).update(change)
    with pytest.raises(ValueError):
        score(rows)
