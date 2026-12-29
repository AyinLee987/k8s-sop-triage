"""Synthetic language and rounding examples. No real test answers."""

from decimal import Decimal

import pytest

from scripts import checkout_median_check as calc


@pytest.fixture
def info():
    raw = [
        "1.00",
        "1.01",
        "1.02",
        "1.03",
        "1.04",
        "1.05",
        "1.06",
        "1.07",
        "1.08",
        "1.09",
        "1.10",
        "1.11",
    ]
    first = "、".join(reversed(raw))
    second = "、".join(["2.00"] * 12)
    return (
        calc.legacy.score.hand.INTRO
        + f"\n甲路全程 {first}。到支付通过超过100毫秒 0 至 0 笔。\n乙路全程 {second}。到支付通过超过100毫秒 0 至 0 笔。"
    )


def test_wrong_median_can_still_be_a_literal_and_explain_difference(info):
    text = "甲路：全程中位数1.01毫秒。\n乙路：全程中位数比甲高0.99毫秒。"
    result = calc.inspect(info, text)
    a, b = result["claims"]
    assert a["flag"] and a["literal"] and Decimal(a["expected"]) == Decimal("1.055")
    assert b["subject"] == "乙甲" and b["flag"] and not b["literal"]
    assert b["consistent_with"] == [text.index("1.01")] == [result["first"]]
    for r in result["claims"]:
        assert text[r["offset"] :].startswith(r["phrase"])
        assert text[r["at"] :].startswith(r["value"])


def test_derived_correct_claim_not_literal(info):
    text = "甲、乙全程中位数分别为1.055和2毫秒。甲路全程P50比乙低0.94ms。"
    a, b, c = calc.inspect(info, text)["claims"]
    assert [r["subject"] for r in (a, b, c)] == ["甲", "乙", "乙甲"]
    assert not a["literal"] and b["literal"] and not c["literal"]
    assert not any(r["flag"] for r in (a, b, c))


@pytest.mark.parametrize(
    "text",
    [
        "甲路全程中位数约1.4毫秒。",
        "甲路全程中位数1.4毫秒左右。",
        "全程中位数1.41毫秒。",
        "甲乙全程中位数分别约1.4和2.2毫秒。",
        "甲：探针全程中位数0.10毫秒。",
        "乙：到支付通过中位数1.40毫秒。",
        "乙全程中位数1.0至1.2毫秒。",
        "甲路全程中位数比甲多0.8毫秒。",
        "甲乙全程中位数1.4毫秒。",
    ],
)
def test_do_not_assert_on_ambiguous_or_approximate_text(text):
    assert calc.findings(text) == []


def test_precision_and_direction(info):
    text = "乙路全程中位数1.99毫秒。甲路全程中位数比乙高0.945毫秒。"
    a, b = calc.inspect(info, text)["claims"]
    assert not a["flag"] and b["flag"] and b["subject"] == "甲乙"
    assert Decimal(b["expected"]) < 0


def test_short_data_refused(info):
    with pytest.raises(ValueError):
        calc.inspect(info.replace("1.01、", ""), "甲路全程中位数1.01毫秒。")
