"""Synthetic fixtures only. The paper's public annotations are checked by the CLI."""

import pytest

from scripts import agentrx_positions as a


def trajectory(root="2"):
    f = [
        {"failure_id": n, "step_number": step, "failure_category": label}
        for n, step, label in zip((1, 2, 3), (20, 20, 10), list(a.PERCENT)[:3], strict=True)
    ]
    return {"failures": f, "root_cause": {"failure_id": root}}


def test_link_before_grouping_and_order_by_step():
    assert a.position(trajectory()) == ([10, 20], 20, list(a.PERCENT)[1])
    assert a.position(trajectory(3)) == ([10, 20], 10, list(a.PERCENT)[2])


@pytest.mark.parametrize("root", ["2.0", "02", 0, True, 1.0, None, 8])
def test_reject_unknown_or_ambiguous_references(root):
    with pytest.raises(ValueError):
        a.position(trajectory(root))


def test_duplicate_ids_and_bad_types():
    for key, value in (("failure_id", 2), ("failure_category", "?"), ("step_number", False)):
        row = trajectory()
        row["failures"][0][key] = value
        with pytest.raises(ValueError):
            a.position(row)


def test_report_both_steps_and_trajectories():
    report = a.summarize([([1], 1), ([2, 3, 4], 4), ([4, 9], 9)])
    assert report["critical_rank"] == {1: 1, 2: 1, 3: 1}
    assert report["by_position"] == {
        "first": {"includes_critical": 1, "positions": 3},
        "last": {"includes_critical": 3, "positions": 3},
        "first_two": {"includes_critical": 2, "positions": 5},
        "all": {"includes_critical": 3, "positions": 6},
    }


def test_refuse_a_substitute_dataset(tmp_path):
    source = tmp_path / "gold.json"
    source.write_bytes(b"[]")
    with pytest.raises(ValueError, match="pinned"):
        a.reproduce(source)
