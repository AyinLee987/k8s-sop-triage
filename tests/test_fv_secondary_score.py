"""Synthetic report keys and decisions, with a brute-force reference."""

import json
from itertools import product
from random import Random

import pytest

from scripts.fv_secondary_score import score

ARMS = ("base", "scope", "path", "original", "all", "rule")


def _rows(labels):
    return [
        {
            "case": c,
            "author": a,
            "arm": arm,
            "rep": rep,
            "item": item,
            "move": arm == "all",
        }
        for (c, a), items in labels.items()
        for arm, rep, item in product(ARMS, (1, 2), items)
    ]


def test_identical_policies_have_no_paired_uncertainty():
    labels = {("alpha", "x"): {2: None}}
    rows = _rows(labels)
    result = score(labels, rows)
    assert result["arms"]["path"]["correct"] == [0, 2]
    assert result["arms"]["scope"]["macro"] == [0, 1]
    assert result["pairs"]["scope"]["correct_delta"] == [0, 0]
    assert result["pairs"]["scope"]["macro_delta"] == [0, 0]
    assert result["arms"]["all"]["possible_harm"] == 2
    assert result["arms"]["oracle"]["possible_harm"] == 0
    assert result["arms"]["oracle"]["correct"] == [2, 2]


def test_opposite_repetitions_cannot_both_match_or_both_fail():
    labels = {("alpha", "x"): {2: None}}
    rows = _rows(labels)
    for r in rows:
        if r["arm"] == "path" and r["rep"] == 2:
            r["move"] = True
    result = score(labels, rows)
    path = result["arms"]["path"]
    assert path["correct"] == [1, 1]
    assert path["macro"] == [0.5, 0.5]
    assert path["disagree"] == path["item_disagree"] == path["possible_harm"] == 1
    assert result["pairs"]["scope"]["correct_delta"] == [-1, 1]
    assert result["pairs"]["scope"]["macro_delta"] == [-0.5, 0.5]


def test_multiple_unknowns_have_an_unrepresented_assignment():
    labels = {("alpha", "x"): {2: None, 3: None}}
    rows = _rows(labels)
    for r in rows:
        if r["arm"] == "path":
            r["move"] = r["rep"] == 2
    result = score(labels, rows)
    assert result["arms"]["path"]["correct"] == [0, 1]
    assert result["arms"]["path"]["item_disagree"] == 2
    assert result["arms"]["path"]["disagree"] == 1


def test_report_not_item_scoring_and_equal_incident_weight():
    labels = {
        ("alpha", "x"): {2: True, 3: False},
        ("alpha", "y"): {2: False},
        ("beta", "x"): {2: True},
    }
    rows = _rows(labels)
    for r in rows:
        if r["arm"] == "path" and r["case"] == "beta":
            r["move"] = True
    result = score(labels, rows)
    assert (result["cases"], result["reports"], result["items"]) == (2, 3, 4)
    assert result["arms"]["base"]["macro"] == [0.25, 0.25]
    path = result["arms"]["path"]
    assert path["correct"] == [4, 4] and path["total"] == 6
    assert path["by_case"] == {"alpha": [0.5, 0.5], "beta": [1, 1]}
    assert path["macro"] == [0.75, 0.75]
    assert path["truths"] == path["kept_truth"] == 4
    assert path["extras"] == 4 and path["moved_extra"] == 2
    assert result["arms"]["all"]["wrong_move"] == 4
    assert result["pairs"]["base"]["macro_delta"] == [0.5, 0.5]
    assert result["arms"]["oracle"]["macro"] == [1, 1]
    assert json.loads(json.dumps(result, allow_nan=False)) == score(labels, rows[::-1])


@pytest.mark.parametrize("remove", [True, False])
def test_invalid_action_is_not_a_protected_true_cause(remove):
    labels = {("alpha", "x"): {2: False, 3: False}}
    rows = _rows(labels)
    if remove:
        rows.pop(0)
    else:
        rows[0]["move"] = None
    result = score(labels, rows)
    base = result["arms"]["base"]
    assert base["correct"] == [1, 1] and base["kept_truth"] == 3
    assert base["missing"] == base["invalid_pairs"] == base["invalid_item_pairs"] == 1
    assert base["disagree"] == base["item_disagree"] == 0
    assert result["pairs"]["base"]["correct_delta"] == [1, 1]


def test_no_trigger_has_no_action_rate():
    result = score({}, [])
    assert result["arms"]["oracle"]["correct"] == [0, 0]
    assert result["arms"]["oracle"]["macro"] == [None, None]
    assert result["pairs"]["scope"]["macro_delta"] == [None, None]


def test_intervals_match_global_enumeration():
    labels = {
        ("alpha", "x"): {2: None, 3: None},
        ("alpha", "y"): {2: True, 4: None},
        ("beta", "x"): {2: None, 3: False},
    }
    rng = Random(127)
    rows = _rows(labels)
    for r in rows:
        if r["arm"] not in ("original", "all"):
            r["move"] = rng.choice((True, False, True, False, None))
    result = score(labels, rows)
    # Enumerate all 16 joint completions, retaining the same label for each
    # item in every repetition and every arm.
    points = []
    for a, b, c, d in product((True, False), repeat=4):
        assigned = {
            ("alpha", "x"): {2: a, 3: b},
            ("alpha", "y"): {2: True, 4: c},
            ("beta", "x"): {2: d, 3: False},
        }
        rates = {}
        for arm in ARMS:
            n = 0
            rate = 0
            for report, items in assigned.items():
                for rep in (1, 2):
                    actual = {
                        r["item"]: r["move"]
                        for r in rows
                        if (r["case"], r["author"]) == report
                        and r["arm"] == arm
                        and r["rep"] == rep
                    }
                    if actual == items:
                        n += 1
                        rate += 0.125 if report[0] == "alpha" else 0.25
            rates[arm] = n, rate
        points.append(rates)
    for arm in ARMS:
        for index, key in enumerate(("correct", "macro")):
            values = [p[arm][index] for p in points]
            assert result["arms"][arm][key] == [min(values), max(values)]
            if arm in result["pairs"]:
                diffs = [p["path"][index] - p[arm][index] for p in points]
                assert result["pairs"][arm][key + "_delta"] == [min(diffs), max(diffs)]


@pytest.mark.parametrize(
    "bad",
    [
        {"item": True},
        {"item": 3},
        {"rep": False},
        {"rep": 3},
        {"move": 1},
        {"arm": "oracle"},
        {"case": "unregistered"},
        {"author": "unregistered"},
    ],
)
def test_invalid_identity_or_action(bad):
    labels = {("alpha", "x"): {2: False}}
    rows = _rows(labels)
    rows[0].update(bad)
    with pytest.raises(ValueError):
        score(labels, rows)


def test_no_duplicate_or_malformed_label():
    labels = {("alpha", "x"): {2: False}}
    rows = _rows(labels)
    with pytest.raises(ValueError, match="duplicate"):
        score(labels, rows + rows[:1])
    with pytest.raises(ValueError, match="label"):
        score({("alpha", "x"): {2: 1}}, rows)
