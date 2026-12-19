"""Separate a synthetic decision error from a provable fault of an actual request."""

import repair_handoff_probe as probe


def test_mutations_include_deferrals_and_identical_requests_with_distinct_goals():
    result = probe.audit()
    assert result["baseline_flags"] == 0
    assert result["counts"] == {
        "changes": 36,
        "other_flags": 0,
        "tool_drafts": 27,
        "detected": 9,
        "quiet": 18,
        "correct_elsewhere": 5,
        "deferred": 9,
        "batch_inputs": 256,
        "different_with_peers": 0,
        "flagged_correct_with_peers": 0,
    }
    rows = result["positions"]
    assert {i: r["correct_elsewhere"] for i, r in rows.items() if "correct_elsewhere" in r} == {
        "1.1": ["A"],
        "1.2": ["A"],
        "3.1": ["A"],
        "3.3": ["K"],
        "4.2": ["A"],
    }
    for row in rows.values():
        actions = [row["correct"], *row["detected"], *row["quiet"], *row["deferred"]]
        assert sorted(actions) == sorted("KABH")
        assert "H" not in row["quiet"] + row["detected"]
