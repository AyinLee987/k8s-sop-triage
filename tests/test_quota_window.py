"""Current measurements cannot retroactively determine sample-period quota."""

from scripts import quota_window as q


def test_time_window_conflict_and_missing():
    normal = {"planned": "B", "m": 300, "leaf": [1, 10], "parent": [2, 10]}
    reduced = {"planned": "A", "m": 30, "leaf": [9, 10], "parent": [7, 10]}
    assert not q.diagnose(normal)
    assert q.diagnose({**reduced, "leaf": [0, 10]}) is None
    assert q.diagnose({**reduced, "parent": [0, 10]}) is None
    assert q.diagnose(None) is None
    assert q.compare(normal, reduced) == {
        "latest_limit": "false_hold",
        "latest_with_counts": "false_hold",
        "aligned": "correct",
        "unavailable": "unknown",
    }
    assert q.compare(reduced, normal)["latest_with_counts"] == "missed"


def test_paired_counts_use_all_seven_overlapping_pairs():
    result = q.check()
    assert result["both_observed"]
    assert [v["direction"] for v in result["pairs"]] == [
        "AB",
        "BB",
        "BA",
        "AB",
        "BA",
        "AA",
        "AB",
    ]
    assert (
        result["totals"]["latest_limit"]
        == result["totals"]["latest_with_counts"]
        == {"correct": 2, "false_hold": 2, "missed": 3}
    )
    assert result["totals"]["unavailable"] == {"unknown": 7}
    assert result["totals"]["aligned"] == {"correct": 7}
