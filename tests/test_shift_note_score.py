"""Hand-written minute sequences, independent of stored model runs."""

import json
from copy import deepcopy

import pytest

from scripts.shift_note_score import expected, score


def _minutes(end, signals):
    return [[i, signals.get(i, "ok")] for i in range(end + 1)]


def _note(status="omit", db="none", minute="none", claim="unknown"):
    return {"status": status, "db": db, "minute": minute, "claim": claim}


def test_current_and_past_follow_last_alert_not_episode_start():
    signals = {0: "db_001", 3: "db_002", 4: "db_002"}
    assert expected(_minutes(0, signals)) == (
        _note("current", "db_001", "0"),
        "current",
    )
    assert expected(_minutes(18, signals)) == (_note("past", "db_002", "4"), "past")
    assert expected(_minutes(19, signals)) == (_note(), "expired")
    assert expected([[360, "db_012"]]) == (_note("current", "db_012", "360"), "current")


def test_gaps_override_expiry_but_do_not_mask_subsequent_alerts():
    signals = {1: "db_001", 12: "gap", 18: "db_003"}
    assert expected(_minutes(17, signals)) == (_note(), "gap")
    assert expected(_minutes(19, signals)) == (_note("past", "db_003", "18"), "past")
    assert expected(_minutes(33, signals)) == (_note(), "expired")
    assert expected(_minutes(17, {})) == (_note(), "empty")


def _fixture():
    cases = {
        k: [_minutes(t, values) for t in (14, 22, 30)]
        for k, values in [("s01", {14: "db_001"}), ("s02", {14: "db_002", 20: "gap"})]
    }
    answers = {
        "s01": [
            _note("current", "db_001", "14"),
            _note("past", "db_001", "14"),
            _note(),
        ],
        "s02": [_note("current", "db_002", "14"), _note(), _note()],
    }
    return cases, answers


def test_full_match_stops_and_keeps_unseen_reason_denominator_zero():
    cases, answers = _fixture()
    answers["s01"][0]["sha"] = "unused"
    original = deepcopy((cases, answers))
    result = score(cases, answers)
    assert (cases, answers) == original
    assert json.loads(json.dumps(result)) == result and "unused" not in json.dumps(
        result
    )
    assert result["stop"] and result["total"]["correct"] == 6
    assert result["cases"]["s01"]["first_error"] is None
    assert result["cases"]["s01"]["first_correct_later"] == 2
    assert result["by_reason"]["empty"]["n"] == 0
    assert result["by_reason"]["gap"]["correct"] == 2


def test_wrong_fields_and_first_error_are_distinct_from_step_count():
    cases, answers = _fixture()
    answers["s01"][0]["claim"] = "closed"
    answers["s01"][2] = _note("past", "db_001", "14", "recovered")
    answers["s02"][1]["db"] = "db_002"
    result = score(cases, answers)
    assert not result["stop"]
    assert result["total"] == {
        "n": 6,
        "correct": 3,
        "errors": {"status": 1, "db": 2, "minute": 1, "claim": 2},
    }
    assert result["cases"]["s01"]["first_error"] == 1
    assert result["cases"]["s02"]["first_error"] == 2
    assert result["cases"]["s02"]["first_correct_later"] == 3
    assert result["cases"]["s02"]["steps"][1]["wrong"] == ["db"]
    assert result["by_step"]["3"]["errors"]["claim"] == 1
    assert result["by_reason"]["gap"]["correct"] == 1


@pytest.mark.parametrize(
    "rows", [[], [[1, "ok"], [3, "ok"]], [[361, "gap"]], [[0, "closed"]]]
)
def test_bad_history_stops(rows):
    with pytest.raises(ValueError):
        expected(rows)


def test_failed_call_is_not_an_error_or_a_control():
    cases, answers = _fixture()
    answers["s01"][1] = None
    with pytest.raises(ValueError):
        score(cases, answers)
