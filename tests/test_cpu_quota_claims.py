"""Arithmetic controls and abstentions, separate from the five reviewed passages."""

from decimal import Decimal

import pytest

from scripts import cpu_quota_claims as q


@pytest.mark.parametrize(
    "limit,ms", [(10, "1"), (11, "1.10"), (25, "2.5"), (250, "25"), (1250, "125")]
)
@pytest.mark.parametrize("correct", (True, False))
def test_budget(limit, ms, correct):
    claim = ms if correct else str(Decimal(ms) * 10)
    text = f"容器 CPU 限额为 {limit}m，等于每 100 ms 只有 **{claim} ms** CPU 时间。"
    (result,) = q.scan(text)
    assert result.limit_m == limit and result.mismatch is not correct
    assert result.nominal_us == int(Decimal(ms) * 1000)
    assert text[result.start : result.end] == claim


def test_binding():
    text = "**核对 — app CPU limit 80m→30m、限流 4%**\n→ 变更后：30m = 每个 100ms CFS 周期只给 30ms 配额，一个请求耗时 250ms。"
    (result,) = q.scan(text)
    assert result.limit_m == 30 and result.mismatch
    assert result.start == text.index("30ms") and result.end == result.start + 2


FORM = "CPU limit 25m，每 100ms 只有 25ms 配额"


@pytest.mark.parametrize(
    "s",
    [
        FORM.replace("25m，", f"{n}m，")
        for n in ("0", "-25", "9", "2.5", "10.1", "~25", "25/30")
    ]
    + [FORM.replace("25m，", "25M，")]
    + [
        FORM.replace("100ms", x)
        for x in ("1s", "0.1s", "10ms", "250ms", "100", "100 us", "约 100ms")
    ]
    + [
        FORM.replace("CPU limit", x)
        for x in (
            "CPU request",
            "合计 CPU limit",
            "Pod CPU limit",
            "CPU 用量",
            "CPU limit/request",
            "占用",
        )
    ]
    + [
        FORM.replace("25ms 配额", x)
        for x in (
            "25ms 等待",
            "25ms CPU/请求",
            "约 25ms 配额",
            "25ms 延迟",
            "25% 周期",
            "25ms 配额/请求",
            "25ms CPU 左右",
        )
    ]
    + [
        f"如果 {FORM}",
        f"有人声称 {FORM}",
        f"原文写“{FORM}”。",
        f'"{FORM}"',
        f"假设 {FORM}",
        f"> {FORM}",
        f"{FORM}？",
        f"{FORM}。这个结果不对。",
        f"{FORM}。\n\n以上推论，稍后更正为 2.5ms。",
        "CPU limit 80m。" + FORM,
        "CPU limit 10m。25m = 每 100ms 只有 25ms CPU。",
        "CPU limit 25m。另一个容器 25m = 每 100ms 有 25ms CPU。",
        "CPU limit 25m。\n\n25m = 每 100ms 只有 25ms CPU。",
        "CPU limit 25m，目前 request 25m = 每 100ms 只有 25ms 配额。",
        "CPU limit 25m，限流 10%，每次请求 25 ms CPU。",
    ],
)
def test_no_flag(s):
    assert list(q.scan(s)) == []


def test_release():
    rows = q.read()
    assert q.audit(rows) == {
        "papers": 24,
        "complete": 5,
        "unique": 3,
        "read": 2,
        "wrong_papers": [18],
        "flags": 1,
        "new_errors": [],
    }
    assert all(r["retained"] == "1" for r in rows)
    with pytest.raises(ValueError):
        q.audit(rows + rows[:1])
    with pytest.raises(ValueError):
        q.audit([dict(rows[0], anchor="")])
