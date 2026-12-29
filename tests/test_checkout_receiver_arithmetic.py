"""Quantized, even-sized arithmetic with no private model sessions."""

from decimal import Decimal

import pytest

from scripts import checkout_receiver_arithmetic as audit


def sample():
    def row(lane, seq):
        return (
            lane + "路全程 " + "、".join(seq) + "。到支付通过超过100毫秒 12 至 12 笔。"
        )

    return "\n".join(
        [
            audit.score.hand.INTRO,
            row("甲", ["707.22"] * 4 + ["723.26", "729.20", "733.15"] + ["801.00"] * 5),
            row("乙", ["937.72"] * 12),
        ]
    )


def test_two_different_claims_can_share_the_same_offset_error():
    text = sample()
    assert audit.stats(text)["left_pair"] == Decimal("726.23")
    entry = {"data": text, "text": "，".join(audit.QUOTES)}
    result = audit.example({"key": entry})
    assert result["difference"] == "206.545"
    assert result["medians"] == ["731.175", "937.72"]
    assert result["consistent_with_left_pair"]
    for wrong in (
        {"key": entry, "other": entry},
        {},
        {"key": dict(entry, text="未引述")},
    ):
        with pytest.raises(ValueError):
            audit.example(wrong)


@pytest.mark.parametrize(
    "fn",
    [
        lambda s: s.replace("733.15、", ""),
        lambda s: s.replace("729.20", "729.2"),
        lambda s: s.replace("乙路全程", "甲路全程"),
        lambda s: s.replace("707.22", "707.222"),
    ],
)
def test_rejects_different_modalities(fn):
    with pytest.raises(ValueError):
        audit.stats(fn(sample()))
