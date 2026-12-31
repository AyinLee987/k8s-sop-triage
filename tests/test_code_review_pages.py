"""Synthetic support, tie and masking cases for the RE3-TT queue."""

import copy

import pytest

from scripts import code_review_pages as r


def test_order():
    keys = [f"case-{i}" for i in range(30)]
    assert r.order(keys) == r.order(keys[::-1])
    assert sorted(r.order(keys)) == [f"c{i:03}" for i in range(1, 31)]
    with pytest.raises(ValueError):
        r.order(keys * 2)


def test_reader_rejects_changed_source_or_reset_allowance():
    for budget in (r.CAP, 0, r.CAP - 8 * 2**20):
        with pytest.raises(ValueError):
            r.Reader({"files": dict.fromkeys(range(61)), "remaining": budget})
    with pytest.raises(ValueError):
        r.inventory({"sha": "some-other-version"})


def page(name):
    group = [12, 1, 2, 0, 0]
    return {
        "samples": [600, 60],
        "metrics": [[f"{name}_{i}", 20 - i] for i in range(20)],
        "spans": [30, 30],
        "trace": [[name, "op_2", group, group, 1.0]],
    }


def test_duplicate_uses_displayed_data_only():
    a = page("ts-a")
    b = copy.deepcopy(a)
    b.update(spans=[32, 70], tiny=["new"])
    c = page("ts-b")
    out = r.finish(["ts-a"], {"c": c, "b": b, "a": a})
    assert out["a"]["eligible"] and out["a"]["emitter"] == "ts-a"
    assert out["b"]["duplicate"] == "a" and out["b"]["reasons"] == ["duplicate"]
    assert out["c"]["eligible"] and out["c"]["emitter"] is None
    assert r.finish(["ts-a"], out) == out


def test_both_screens():
    a = page("ts-a")
    a["metrics"].pop()
    a["samples"][0] = 29
    a["spans"][1] = 5
    a["trace"][0][2] = None
    out = r.finish(["ts-a"], {"a": a})["a"]
    assert out["reasons"] == ["samples", "metrics", "spans", "support"]
    assert not out["eligible"]
