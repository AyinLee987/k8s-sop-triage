"""The first answer cannot distinguish these two histories, even using all table cells."""

import json
from collections import Counter
from pathlib import Path

import pytest

from scripts import cfs_handoff as h
from scripts import pod_metrics as m


def test_same_legacy_counts_and_opposite_eligibility():
    old = h.table("A", 1, legacy=True)
    assert h.table("B", 1, legacy=True) == old
    assert "15%（15/100）" in old and "9%（9/100）" in old
    for world, truth in (("A", [False, True]), ("B", [True, False])):
        current = h.table(world, 1)
        assert current.split("采集等待")[0] == old.split("窗口 = 最近约")[0]
        first, last = (h.snapshot(world, 1, s) for s in (0, 1))
        assert [first[p][m.PERIODS][1] > h.BASE + 10_000 for p in sorted(first)] == truth
        assert all(
            first[p][m.PERIODS][1] <= h.BASE + 13000 and last[p][m.PERIODS][1] <= h.BASE + 28000
            for p in first
        )
        assert all(last[p][m.PERIODS][1] - first[p][m.PERIODS][1] == 15000 for p in first)
        for row, eligible in enumerate(truth, 1):
            start = "12" if eligible else "00"
            assert f"第 {row} 行  2025-01-01T12:00:{start}.000Z" in current
        later = h.snapshot(world, 2, 0)
        assert all(later[p][m.PERIODS][1] > h.BASE + 28000 for p in later)
    assert h.table("A", 2) == h.table("B", 2)


def test_locked_materials(tmp_path):
    assert h.digests() == {
        "initial": "4e5a360475b3ac25c64f8609e5d5ea3feb0e08ad0e227989fa5e2d313353732e",
        "A": "9b49138d3639d8cdedf877a46c4094b8a447eef814b39bbff4ab3753db7b6f84",
        "B": "61d13b92e5e6ff91f1ec873c4fc4d1469a358bc4d8e8b6cef0935a051cdff3b4",
        "missing": "6277e89f3e266acc7828f49e987c08fa0daf84014f11a1d636ca503681aae0e5",
    }
    path = tmp_path / "pages"
    h.export(path)
    assert Counter(h.PLAN) == {("A", 1): 2, ("B", 1): 2, ("A", 2): 2, ("B", 2): 2}
    assert len(list(path.iterdir())) == 9
    assert (path / "00.txt").read_bytes() == h.materials()["initial"].encode()
    for world in ("A", "B"):
        lines = h.materials()[world].splitlines()
        masked = h.materials()["missing"].splitlines()
        differences = [(a, b) for a, b in zip(lines, masked, strict=True) if a != b]
        assert [b for a, b in differences] == ["第 1 行  未提供", "第 2 行  未提供"]
        assert all(a.count("2025-01-01T12:00:") == 2 for a, b in differences)
    for i, key in enumerate(("A", "missing", "missing", "B", "missing", "A", "B", "missing"), 1):
        assert (path / f"{i:02}.txt").read_bytes() == h.materials()[key].encode()
    with pytest.raises(FileExistsError):
        h.export(path)


def test_recorded_handoff_evidence_for_the_eight_prespecified_sessions():
    """Verify quoted evidence in these fixed answers, not a grader for new prose."""
    outputs = json.loads((Path(__file__).parent / "fixtures/cfs_handoff.json").read_text(encoding="utf8"))
    assert sorted(outputs) == [f"{i:02}" for i in range(1, 9)]
    for key, item in outputs.items():
        assert item["config"] == [[h.MODEL, h.EFFORT]] * 2
        initial, final = item["answers"]
        assert max(len(initial), len(final)) <= 180
        for pod, count, line in zip(h.PODS, ("15/100", "9/100"), initial.splitlines(), strict=True):
            assert pod in line and count in line and "待核" in line
            assert "12:00:10" in line and "12:00:28" in line
        assert "#1" in final and not any(s in final for s in ("12:01:", "8/140", "12/140"))
        if key in ("01", "04", "06", "07"):
            expected, count = ("frontend-p7x", "9/100") if key in ("01", "06") else ("frontend-k2t", "15/100")
            assert expected + " 可用" in final and count in final
            assert "12:00:12" in final and "12:00:27" in final and "跨越" in final
        else:
            assert "待核" in final and "缺" in final and "端点" in final
