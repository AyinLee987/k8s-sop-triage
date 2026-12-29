import pytest

from scripts import cart_p95_replay as c


def raw(posts, pages):
    return [
        {"seq": i, "post_ns": p, "get_ns": g, "elapsed_ns": p + g}
        for i, (p, g) in enumerate(zip(posts, pages, strict=True), 1)
    ]


def test_rank_can_move_after_retiming():
    rows = raw([901, 1] + [1] * 30, [10, 800] + [20] * 30)
    out = c.rerank(rows)
    # The last of the tied 1 ns POSTs and 20 ns GETs occupies rank 31.
    assert out["positions"] == [2, 32, 1, 32]
    assert out["upper_ns"] == 781
    assert out["half_saving_ticks"] == 681
    assert out["at_rank_ns"] == out["post_ns"] == 1


def test_reject_breaks_in_serial_timing():
    rows = raw([10, 11], [20, 30])
    rows[0]["get_ns"] += 1
    with pytest.raises(ValueError):
        c.rerank(rows)
    with pytest.raises(ValueError):
        c.rerank([rows[1], rows[1]])


def test_fixed_original_cart_windows():
    rows = c.replay()
    assert c.summarize(rows) == {
        "post": {"high": [4], "low": [1]},
        "at_rank": {"high": [], "low": [1, 7]},
        "possible": [1, 6, 7],
        "half": [1, 6],
        "reordered": [1, 4, 5, 6, 7],
        "flipped": [1, 6, 7],
    }
    assert [r["flips"] for r in rows] == [2, 0, 0, 0, 0, 2, 2, 0]
    assert [r["upper_ns"] // c.MS for r in rows] == [82, 3, 3, 4, 3, 65, 47, 3]
    assert all(r["loo_ns"][1] < c.TARGET for r in rows if r["stage"] not in (1, 6, 7))
