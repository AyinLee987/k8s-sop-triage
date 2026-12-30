"""Strict handling of unknown pages, simultaneous replies and empty returns."""

import pytest

from scripts import priority_visibility as a


def make(*states):
    return [{"state": s} for s in states]


def test_repeated_empty_ignores_unverified_and_nonempty_calls():
    logs = {
        "one": make("empty", "empty", "unknown"),
        "two": make("empty", "empty", "data"),
        "three": make("empty"),
    }
    assert a.pick(logs, "most") is None
    assert a.pick(logs, "empty") == "three"
    assert a.pick(logs, "repeated") is None
    logs["three"].append({"state": "empty"})
    assert a.pick(logs, "repeated") == "three"
    logs["four"] = make("empty", "empty")
    assert a.pick(logs, "repeated") is None


@pytest.mark.parametrize(
    ("visible", "stage"),
    [(1, "before"), (3, "before"), (4, "batch"), (6, "later"), (None, "none")],
)
def test_visibility_is_not_issue_order(visible, stage):
    assert a.first_stage(visible, 3) == stage


def test_missed_service_can_have_only_empty_pages_even_if_another_service_wins():
    r = {
        "last": 5,
        "turn": 4,
        "logs": {"a": [{"state": "empty", "turn": 1}], "b": []},
        "metrics": {"a": [(2, 3)]},
        "picks": {"most": "b", "empty": None, "repeated": "a"},
    }
    grade = {"exact": True, "issue": "location"}
    g = {"correct": {"b"}, "location": {"a"}, "mechanism": set()}
    v = a.score(r, g, grade)
    assert (
        v["targets"][0]["log_when"] == "none"
        and v["targets"][0]["metric_when"] == "before"
    )
    assert v["actions"] == {"most": "other", "empty": "skip", "repeated": "missed"}


def test_archive_keeps_every_target_and_repeated_control():
    result = a.verified()
    assert len(result["cases"]) == 42
    assert sum(len(v["targets"]) for v in result["cases"].values()) == 54
    assert result["focus"]["targets"] == 10 and result["correct"]["targets"] == 43
    assert result["actions"]["repeated"]["picked"] == 5
    assert all(not row["missed_target"] for row in result["actions"].values())
