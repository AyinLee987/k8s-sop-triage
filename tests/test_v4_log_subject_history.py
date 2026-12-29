"""Presence in a text, availability and chronological order are different checks."""

import pytest

from scripts import v4_log_subject_history as d


def test_name_boundaries_do_not_assume_a_shared_prefix():
    assert d.contains("| p-t-3 |", "p-t-3")
    assert not d.contains("p-t-35", "p-t-3")
    assert not d.contains("p-t-3.123", "p-t-3")
    assert not d.contains("q-p-t-3", "p-t-3")


def test_absent_neighbor_is_not_a_negative_observation():
    pods = {"a": {"past"}, "b": {"other"}}
    assert d.neighbor([], pods, "past") == {"nearest": None, "any": None, "windows": 0}
    assert d.neighbor(["b", "a"], pods, "past") == {
        "nearest": False,
        "any": True,
        "windows": 2,
    }


def test_late_and_inflight_lists_not_available_at_first_use():
    rows = [
        {"op": "events", "n": i, "duration": 0.1, "at": t, "lines": 3}
        for i, t in enumerate([0, 0.9, 2], 1)
    ]
    assert d.available(rows, {"at": 1, "n": 3}, "events") == rows[:1]


def test_frozen_name_level_denominators_and_query_positions():
    data = d.h.get(d.FILE)
    counts = d.summarize(data)["v4"]
    assert counts["objects"] == 107
    assert (
        counts["authors_by_object"]
        == counts["events_prior"]
        == counts["pods_prior"]
        == 196
    )
    assert counts["matching_pods"] == counts["shared"] == 89
    assert counts["matching_events"] == 88
    assert counts["paper"] == counts["old_event_line"] == 1
    assert counts["earlier_seen"] == counts["later_seen"] == counts["ticket"] == 0
    data["history"][0]["reads"]["sol"]["events"] = []
    with pytest.raises(ValueError):
        d.summarize(data)
