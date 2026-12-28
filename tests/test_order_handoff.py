from collections import Counter

from scripts import order_handoff as m

TICKETS = ["1010101010101010", "2121212121212121", "3232323232323232"]


def test_information_released_only_at_second_turn():
    lines = {str(i): f"line{i}" for i in range(8)}
    first = set()
    for block in range(1, 9):
        a, steps = m.task(lines, (block, False), TICKETS)
        b, other = m.task(lines, (block, True), TICKETS)
        assert a == b and steps[1:] == other[1:]
        assert steps[0]["text"].count("未展示") == 2
        assert steps[0]["text"] == other[0]["text"].replace(
            "支付 P 所收币种 L", "支付 P 所收币种 未展示"
        ).replace("支付 Q 所收币种 T", "支付 Q 所收币种 未展示")
        assert "币种" not in a and not any(t in a for t in TICKETS[1:])
        assert all(line in a for line in lines.values())
        assert all(t == s["ticket"] for t, s in zip(TICKETS, steps, strict=True))
        assert "订单" + ("甲" if block % 2 else "乙") in a
        assert m.session.LAST in steps[2]["text"]
        assert "issues" not in steps[1]["text"]
        first.add(a)
    assert len(first) == 8


def test_balanced_repeats_and_model():
    assert m.h.EXECUTOR == "gpt-6.2-sol"
    assert len(m.design()) == 16
    assert Counter(m.design().values()) == {
        (block, arm): 1 for block in range(1, 9) for arm in (True, False)
    }
