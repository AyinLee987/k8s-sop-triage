"""R416. A synthetic day with minute offsets only."""

import json
from copy import deepcopy

import pytest

from scripts.clock_history_score import score

DAY = "2020-01-01"


def _event(minute, reason="db close", name="db_001"):
    return {"day": DAY, "minute": minute, "component": name, "reason": reason}


def _day(*episodes, missing=()):
    handoffs = {}
    for m in range(45, 361, 15):
        current = None
        for t in range(m - 14, m + 1):
            if t in missing:
                current = None
            for a, b, name in episodes:
                if a <= t <= b:
                    current = [a, t, name]
        handoffs[str(m)] = {
            "now": current if current and current[1] == m else None,
            "history": current,
        }
    return {
        DAY: {
            "episodes": list(episodes),
            "missing": list(missing),
            "handoffs": handoffs,
        }
    }


def test_left_open_intervals_strict_start_and_historical_rescue():
    days = _day([34, 40, "db_001"], [45, 50, "db_001"], [65, 80, "db_001"])
    events = {"equal": _event(45), "recovered": _event(49.5), "live": _event(61)}
    before = deepcopy((days, events))
    out = score(days, events)
    assert before == (days, events)
    assert json.loads(json.dumps(out)) == out
    assert out["episodes"] == 3 and out["minutes"] == 29
    assert out["events"]["equal"]["handoff"] == 45
    assert out["events"]["equal"]["already"] == [[45, 50, "db_001"]]
    assert out["events"]["equal"]["hit"] == []
    assert out["events"]["recovered"]["past"]
    assert not out["events"]["recovered"]["hit"]
    assert out["events"]["live"]["now"] == [65, 75, "db_001"]
    assert out["close"]["now"] == ["live"]
    events["recovered"] = _event(60.5)
    events["early"] = _event(33.5)
    days = _day([34, 40, "db_001"], [65, 80, "db_001"])
    out = score(days, events)
    assert out["close"]["gain"] == ["early"] and out["passed"]
    assert out["groups"]["close"]["n"] == 2
    assert out["days"][DAY]["mixed"] == [45, 75]


def test_not_every_correct_new_episode_is_a_rescue():
    days = _day(
        [34, 38, "db_001"],
        [39, 41, "db_002"],
        [51, 55, "db_001"],
        [77, 78, "db_001"],
        missing=[56],
    )
    events = {"a": _event(32), "b": _event(49), "c": _event(70)}
    out = score(days, events)
    assert out["close"]["new_correct"] == ["a", "b", "c"]
    assert out["close"]["new_wrong"] == out["close"]["added_wrong_db"] == ["a"]
    assert not out["close"]["gain"] and not out["gate"]["no_wrong_db"]
    assert out["events"]["a"]["overwritten"]
    assert out["events"]["b"]["cleared"] and out["events"]["b"]["handoff_gap"]
    assert out["events"]["c"]["after_handoff"]
    assert out["groups"]["close"]["full"] == 2


def test_mixed_events_count_once_per_handoff_in_each_group():
    events = {"a": _event(31), "b": _event(32, "CPU"), "c": _event(33, "CPU")}
    out = score(_day([38, 39, "db_001"]), events)
    assert out["close"]["gain"] == ["a"]
    assert out["groups"]["other"]["n"] == 1
    assert out["by_reason"]["CPU"]["history"] == 2
    assert out["groups"]["other"]["added"] == [DAY + "/045"]
    assert out["groups"]["unlabelled"]["n"] == 21
    assert not out["gate"]["no_other"] and not out["passed"]


def test_budget_includes_unlabelled_handoffs_even_with_gaps():
    events = {"a": _event(31), "b": _event(55, "CPU")}
    days = _day([38, 39, "db_001"], [62, 66, "db_003"], missing=[90])
    out = score(days, events)
    blank = out["groups"]["unlabelled"]
    assert blank["n"] == 20 and blank["full"] == 19
    assert blank["added_rate"] == 0.05 and blank["full_rate"] == 1 / 19
    assert out["passed"]
    events["c"] = _event(95, "CPU")
    assert not score(days, events)["gate"]["budget"]


def test_edges_of_observation_and_last_minute_are_not_dropped():
    events = {
        "early": _event(12),
        "left": _event(30),
        "end": _event(360),
        "late": _event(361),
    }
    out = score(_day([27, 29, "db_001"], [360, 360, "db_001"]), events)
    assert out["unmatched"] == ["early", "late", "left"]
    assert out["events"]["early"]["early"]
    assert out["events"]["early"]["first_correct"] == 27
    assert out["events"]["end"]["truncated"] and out["events"]["end"]["handoff"] == 360
    assert len(out["close"]["ids"]) == 4 and not out["close"]["history"]


def test_cannot_recover_a_history_item_from_before_missing_observations():
    days = _day([33, 36, "db_001"], missing=[40])
    days[DAY]["handoffs"]["45"]["history"] = [33, 36, "db_001"]
    with pytest.raises(ValueError):
        score(days, {"event": _event(32)})
