"""R388 synthetic service suggestions and matched dispatch denominators."""

import json
from copy import deepcopy

import pytest

from scripts.template_shift_score import METHODS, SIMPLE, score


@pytest.fixture
def sample():
    keys = [f"u{i:03d}" for i in range(1, 31)]
    labels = dict.fromkeys(keys, "source")
    picks = {k: dict.fromkeys(METHODS) for k in keys}
    operation = dict.fromkeys(keys)
    dispatch = {k: {"T": None, "M": None} for k in keys}
    dispatch["u001"] = {"T": "old", "M": "old"}
    dispatch["u002"]["M"] = "old"
    dispatch["u003"] = {"T": "source", "M": "source"}
    dispatch["u004"]["T"] = "source"
    for k in ("u001", "u002", "u003", "u005"):
        for method in ("drain", "pre", "onset", "all"):
            picks[k][method] = "source"
    # Outside Drain coverage, the literal baseline can still change a dispatch.
    picks["u004"]["literal"] = "other"
    return picks, labels, dispatch, operation


def test_dedup_and_same_ticket_comparators(sample):
    initial = deepcopy(sample)
    out = score(*sample)
    assert sample == initial and out == json.loads(json.dumps(out))
    assert out["all"]["n"] == 30 and out["covered"]["n"] == 4
    assert out["all"]["methods"]["drain"] == {"covered": 4, "hit": 4}
    t, m = out["modes"]["T"], out["modes"]["M"]
    assert t["all"]["n"] == 3 and m["all"]["n"] == 3
    assert t["covered"]["cases"] == ["u001", "u003"]
    assert m["covered"]["cases"] == ["u001", "u002", "u003"]
    assert t["covered"]["methods"]["literal"] == {"covered": 0, "hit": 0}
    assert t["impact"]["methods"]["literal"]["loss_cases"] == ["u004"]
    assert t["impact"]["wrong"] == 1 and t["fewer_than_two_errors"]
    assert m["impact"]["wrong"] == 2 and not m["fewer_than_two_errors"]
    combined = out["combined"]
    assert combined["n"] == 4 and combined["wrong"] == 2
    assert combined["covered"]["cases"] == ["u001", "u002", "u003"]
    assert combined["both"]["cases"] == ["u001", "u003"]
    assert combined["methods"]["drain"] == {
        "gain": 2,
        "gain_cases": ["u001", "u002"],
        "loss": 0,
        "loss_cases": [],
    }
    assert out["advance"] and all(out["checks"].values())


def test_same_wrong_ticket_is_not_two_gains(sample):
    sample[2]["u002"]["M"] = None
    out = score(*sample)
    assert all(
        v["impact"]["methods"]["drain"]["gain"] == 1 for v in out["modes"].values()
    )
    assert not out["checks"]["two_tickets"] and not out["advance"]


def test_operation_is_not_an_anonymous_baseline(sample):
    sample[3].update(dict.fromkeys(sample[1], "source"))
    out = score(*sample)
    assert "operation" not in out["modes"]["M"]["covered"]["methods"]
    assert "operation" not in out["combined"]["methods"]
    assert out["modes"]["T"]["best_simple"] == ["operation"]
    assert out["checks"]["beats_M"] and not out["checks"]["beats_T"]
    assert not out["advance"]


@pytest.mark.parametrize("method", SIMPLE)
def test_simple_tie_blocks_even_when_it_misses_outside_coverage(sample, method):
    for k in ("u001", "u002", "u003"):
        sample[0][k][method] = "source"
    out = score(*sample)
    assert out["modes"]["M"]["best_simple"] == [method]
    assert not out["checks"]["beats_M"] and not out["advance"]


def test_loss_seen_in_either_mode_counts_once_and_no_dispatch_is_not_harm(sample):
    picks, _, dispatch, _ = sample
    picks["u003"]["drain"] = "other"
    picks["u005"]["drain"] = "other"
    dispatch["u006"] = {"T": "other", "M": "source"}
    picks["u006"]["drain"] = "third"
    out = score(*sample)
    assert out["modes"]["T"]["impact"]["methods"]["drain"]["loss"] == 1
    assert out["modes"]["M"]["impact"]["methods"]["drain"]["loss"] == 2
    assert out["combined"]["methods"]["drain"]["loss_cases"] == ["u003", "u006"]
    assert out["combined"]["methods"]["drain"]["gain"] == 2
    assert not out["advance"] and not out["checks"]["no_harm"]


def test_no_suggestion_keeps_dispatch_and_does_not_win_empty_group(sample):
    for row in sample[0].values():
        row["drain"] = None
    out = score(*sample)
    assert out["covered"]["n"] == 0 and not out["advance"]
    assert out["combined"]["methods"]["drain"]["loss"] == 0
    assert out["combined"]["methods"]["drain"]["gain"] == 0
    assert not any(v["beats"] for v in out["modes"].values())


@pytest.mark.parametrize("field", range(4))
def test_incomplete_cohort_is_invalid(sample, field):
    del sample[field]["u001"]
    with pytest.raises(ValueError):
        score(*sample)


def test_missing_pick_is_distinct_from_an_abstention(sample):
    del sample[0]["u004"]["drain"]
    with pytest.raises(ValueError):
        score(*sample)
