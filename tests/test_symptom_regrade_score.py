"""Distinguish an independent reading from a different diagnosis."""

import pytest

from scripts import symptom_regrade_score as score


def test_paired_missing_and_loss():
    plans = {s: {"O": [], "C1": [2]} for s in ["H01", "N001", "N002", "N003"]}
    good = {"success": True, "strict": False, "extra": 0}
    bad = {"success": False, "strict": False, "extra": 1}
    reads = {
        ("N001", (), 1): good,
        ("N001", (2,), 1): bad,
        ("N002", (), 1): bad,
        ("N002", (2,), 1): good,
        ("N003", (), 1): good,
        ("N003", (2,), 1): None,
    }
    out = score.compare(plans, reads, "C1", 1, "N")
    assert out["success"] == {
        "n": 2,
        "base": 1,
        "now": 1,
        "gain": ["N002"],
        "loss": ["N001"],
        "missing": ["N003"],
        "extra": 1,
    }
    assert out["strict"]["now"] == 0
    with pytest.raises(KeyError):
        score.compare(plans, reads, "C1", 2, "N")


def test_archive_is_complete_and_distinguishes_editor_from_reader():
    data = score.check()
    assert data["versions"] == {"H": 48, "N": 13} and data["new"]["valid"] == 14
    for read in data["per_read"]["N"]:
        values = read["vs_original"]
        assert [
            values[a]["success"]["now"]
            for a in ("O", "R", "A1", "A2", "B1", "B2", "C1", "C2")
        ] == [3, 4, 3, 3, 3, 3, 6, 5]
    assert [
        read["vs_original"]["C1"]["success"]["now"] for read in data["per_read"]["H"]
    ] == [25, 24]
    with pytest.raises(ValueError):
        score.scores({})
