"""Held-out matching checks on artificial utterances."""

import pytest
from test_checkout_median_check import info as info  # noqa: PLC0414

from scripts import checkout_median_replay as replay


@pytest.fixture()
def pair(info):
    raw = "甲全程中位数1.055毫秒。乙全程中位数1.00毫秒。"
    given = replay.task.INTRO + "\n" + info + "\n同窗补到的存活检查。测试"
    items = {"05": {"given": given, "text": raw}}
    rows = [
        ["05", raw.index(v), v, s, "exact"]
        for s, v in [("甲", "1.055"), ("乙", "1.00")]
    ]
    values = {
        "texts": replay.h.digest({"05": raw}),
        "readers": [rows, rows],
        "final": rows,
        "notes": "",
    }
    return items, values


def test_match_and_literal_false_positive(pair):
    result = replay.evaluate(*pair)
    assert result["matched"] == 2
    assert (
        len(result["literal"]["false"]) == 1 and len(result["literal"]["alerts"]) == 2
    )
    assert result["recomputed"]["false"] == []
    assert result["recomputed"]["correct"] == [("05", pair[1]["final"][1][1])]


def test_empty_review_is_not_a_negative_error_label(pair):
    items, labels = pair
    labels.update(readers=[[], []], final=[])
    result = replay.evaluate(items, labels)
    assert result["matched"] == result["exact"] == 0
    assert len(result["recomputed"]["false"]) == 1 and len(result["extra_spans"]) == 2


@pytest.mark.parametrize(
    "change",
    [
        lambda v: v["final"][0].__setitem__(1, 3),
        lambda v: v["readers"].__setitem__(0, []),
        lambda v: v.update(texts="changed"),
    ],
)
def test_mismatched_vote(pair, change):
    change(pair[1])
    with pytest.raises(ValueError):
        replay.evaluate(*pair)
