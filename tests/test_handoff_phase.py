"""R417. Test phase sampling on invented alerts at handoff boundaries."""

import pytest

from scripts import handoff_phase as p


def test_balanced_shifts_and_checked_bounds():
    slots = [t for x in p.OFFSETS for t in p.ticks(x)]
    assert sorted(slots) == list(range(45, 360))
    assert all(len(p.ticks(x)) == 21 for x in p.OFFSETS)
    with pytest.raises(ValueError):
        p.ticks(15)


def test_sparse_expansion_does_not_keep_stale_episodes():
    m = {t: ("none", None) for t in range(20, 361)}
    m[45] = ("suggest", "db_001")
    m[125] = ("suggest", "db_002")
    m[126] = ("gap", None)
    baseline = p.timeline.replay(m, p.ticks(0))
    for i in p.OFFSETS:
        out = p.expand(baseline, i, p.project(m, i))
        assert out == p.timeline.replay(m, p.ticks(i))
        assert out["handoffs"][str(45 + i)]["history"] == [45, 45, "db_001"]
        assert not out["handoffs"][str(60 + i)]["history"]


def test_bad_slot_rejected():
    with pytest.raises(ValueError):
        p.expand({}, 0, {"46": [None, None]})
