"""Check source anchoring and independent quota edits on numbered reports."""

import pytest

from scripts import monitor_quota_edit as editor

TEXT = "001 上限 40m\n002 每 100ms 只有 40ms 配额，等待 40ms\n"
ITEM = {
    "limit_line": 1,
    "limit_quote": "上限 40m",
    "limit_m": 40,
    "period_line": 2,
    "period_quote": "每 100ms",
    "period_ms": 100,
    "budget_line": 2,
    "budget_quote": "只有 40ms 配额",
    "budget_ms": "40",
    "suggest_ms": "4",
}
START = len("002 每 100ms 只有 ")


@pytest.mark.parametrize(
    "old,suggestion,a,b",
    [
        ("40", "4", "4", "4"),
        ("40", "3.5", "3.5", "4"),
        ("40", "40", None, "4"),
        ("4", "5", "5", None),
        ("4", "4", None, None),
    ],
)
def test_independent_edits_only_when_value_changes(old, suggestion, a, b):
    quote = f"只有 {old}ms 配额"
    text = TEXT.replace(ITEM["budget_quote"], quote)
    item = dict(ITEM, budget_quote=quote, budget_ms=old, suggest_ms=suggestion)
    assert editor.patches(text, {"items": [item]}) == {
        "accepted": 1,
        "rejected": 0,
        "A": [[2, START, old, a]] if a else [],
        "B": [[2, START, old, b]] if b else [],
    }


def test_two_budgets_same_line_keep_original_offsets_and_other_numbers():
    text = "001 上限 5m、上限 25m\n002 每 50ms 甲有 40ms，乙有 40ms，等待 40ms\n"
    items = [
        dict(
            ITEM,
            limit_quote=f"上限 {m}m",
            limit_m=m,
            period_quote="每 50ms",
            period_ms=50,
            budget_quote=f"{name}有 40ms",
        )
        for m, name in [(5, "甲"), (25, "乙")]
    ]
    result = editor.patches(text, {"items": items})
    assert result["accepted"] == 2
    assert editor.apply_edits(text, result["B"]) == (
        "001 上限 5m、上限 25m\n002 每 50ms 甲有 1ms，乙有 1.25ms，等待 40ms\n"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"limit_line": True},
        {"period_line": 0},
        {"budget_line": 3},
        {"budget_line": 1},
        {"limit_quote": "上限40m"},
        {"period_quote": "每 100"},
        {"budget_quote": "40ms"},
        {"budget_quote": "只有 40ms 配额，等待 40ms"},
        {"limit_m": 4},
        {"period_ms": 10},
        {"budget_ms": "0"},
        {"suggest_ms": "-1"},
        {"suggest_ms": "0"},
        {"suggest_ms": True},
        {"suggest_ms": "NaN"},
        {"suggest_ms": "4ms"},
    ],
)
def test_invalid_item_cannot_change_either_arm(change):
    answer = {"items": [dict(ITEM, **change)]}
    assert editor.patches(TEXT, answer) == {
        "accepted": 0,
        "rejected": 1,
        "A": [],
        "B": [],
    }


@pytest.mark.parametrize(
    "old,new,change",
    [
        ("上限 40m", "上限 40m、上限 40m", {}),
        ("每 100ms", "每 100ms，每 100ms", {}),
        ("上限 40m", "上限 40ms", {}),
        ("上限 40m", "上限 0m", {"limit_quote": "上限 0m", "limit_m": 0}),
        ("每 100ms", "每 0ms", {"period_quote": "每 0ms", "period_ms": 0}),
        ("每 100ms", "每 100m", {"period_quote": "每 100m"}),
        ("只有 40ms", "只有 0ms", {"budget_quote": "只有 0ms", "budget_ms": "0"}),
        ("只有 40ms", "只有 40m", {"budget_quote": "只有 40m"}),
        ("只有 40ms", "只有 140ms", {"budget_quote": "40ms 配额"}),
        ("只有 40ms", "只有 0.40ms", {"budget_quote": "40ms 配额"}),
    ],
)
def test_validate_units_and_boundaries_in_original_line(old, new, change):
    answer = {"items": [dict(ITEM, **change)]}
    assert editor.patches(TEXT.replace(old, new), answer) == {
        "accepted": 0,
        "rejected": 1,
        "A": [],
        "B": [],
    }


def test_invalid_item_does_not_discard_valid_sibling():
    answer = {"items": [dict(ITEM, budget_line=99), ITEM]}
    result = editor.patches(TEXT, answer)
    assert (result["accepted"], result["rejected"]) == (1, 1)
    assert result["A"] == result["B"] == [[2, START, "40", "4"]]


def test_different_quotes_pointing_to_same_budget_conflict():
    answer = {"items": [ITEM, dict(ITEM, budget_quote="40ms 配额", suggest_ms="3")]}
    assert editor.patches(TEXT, answer) == {
        "accepted": 0,
        "rejected": 2,
        "A": [],
        "B": [],
    }


@pytest.mark.parametrize(
    "edits",
    [
        [[2, START, "41", "4"]],
        [[2, START, "40", "4"], [2, START, "40", "4"]],
        [[2, START, "40", "4"], [2, START + 1, "0", "5"]],
    ],
)
def test_apply_rejects_stale_duplicate_or_overlapping_edits(edits):
    with pytest.raises(ValueError):
        editor.apply_edits(TEXT, edits)
