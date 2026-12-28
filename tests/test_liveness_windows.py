"""Paired window checks. A profile is not a network diagnosis."""

import csv
from collections import Counter
from dataclasses import replace
from io import StringIO

import pytest

from scripts import liveness_windows as study


def test_replay(capsys):
    study.main()
    content = capsys.readouterr().out
    assert content == study.PAPER.read_text(encoding="utf-8")
    rows = list(csv.DictReader(StringIO(content)))
    assert len(rows) == 52
    assert Counter(r["state"] for r in rows)["invalid"] == 14


def test_predeclared_profiles():
    examples = {k: study.paired(a, b) for k, a, b in study.controls()}
    for name, observed in examples.items():
        if name in ("normal", "business_only", "boundary"):
            assert [v.slow for v in observed] == [0, 0]
        elif name in ("cart_path", "redis_path", "both_paths"):
            assert [v.slow for v in observed] == {
                "cart_path": [3, 0],
                "redis_path": [0, 6],
                "both_paths": [3, 6],
            }[name]
            assert not any(v.failures or v.cumulative_ms > 100 for v in observed)
        elif name in ("one_spike", "started_before_boundary", "started_inside"):
            assert [v.slow for v in observed] == [1, 0]
        elif name in ("short_burst", "recovery", "shared_pause_sampled_by_cart"):
            assert [v.slow for v in observed] == [2, 0]
        elif name != "worker_specific":
            assert "invalid" in {v.state for v in observed}
    assert examples["started_before_boundary"] == examples["started_inside"]
    assert examples["normal"] == examples["business_only"]
    assert examples["shared_pause_sampled_by_cart"] == examples["short_burst"]
    assert examples["worker_specific"] == examples["redis_path"]
    assert examples["one_spike"][0].mean_ms == examples["cart_path"][0].mean_ms == 200
    assert examples["short_burst"][0].state == "majority"
    assert examples["recovery"][0].state == "minority"
    assert examples["failure"][1].failures == 2
    assert examples["unknown"][1].unknowns == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("node", "other"),
        ("at", 31),
        ("epoch", "new"),
        ("uid", "cart-1"),
        ("pod", "cart"),
    ],
)
def test_unpaired(key, value):
    cart = study.fixture([2] * 3)
    redis = study.fixture([2] * 6, lane="redis")
    with pytest.raises(ValueError):
        study.paired(cart, (redis[0], replace(redis[1], **{key: value}), redis[2]))


@pytest.mark.parametrize(
    "key,value",
    [
        ("count", True),
        ("restarts", -1),
        ("success", 2.5),
        ("le", False),
        ("uid", ""),
        ("total", float("nan")),
    ],
)
def test_requires_checked_values_even_for_an_iterator(key, value):
    a, b, c = study.fixture([2] * 3)
    assert study.analyze(iter((a, b, replace(c, **{key: value})))).state == "invalid"
