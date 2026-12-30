"""Changing scope cues must leave the report authors' actual claims in place."""

from collections import Counter

import pytest

from scripts import impact_context as q


@pytest.mark.parametrize(
    "first,second",
    [
        ("返回 500 的请求 1 个；", "失败 1 次（卡种拒收，返回 400）。"),
        ("前端返回 HTTP 5xx 共 0 次。", "失败 0 次（非 2xx）。"),
        (
            "前端返回 HTTP 5xx 共 1 次。",
            "失败 1 次（非 2xx）。其中 1 次前端 HTTP 500 对应卡种拒收（按请求编号核对）。",
        ),
    ],
)
def test_exact_preservation(first, second):
    prefix = "用户反馈：慢，没有报错。\n" + q.HEADER + "最近 90 秒，P90 46 毫秒。"
    stage = "下单中位数 20 毫秒。下单 7 次"
    other = "\n原指标表\n"
    writing = q.START + "\n" + q.prior.base.FORMAT_V4
    ticket = prefix + first + stage + "，" + second + "\n" + writing + other
    data = {"工单": ticket, "初稿": [{"cause": "失败 1 次。"}]}
    for arm in q.ARMS:
        t = (
            prefix + stage + "。"
            if arm in ("stats", "both")
            else prefix + first + stage + "，" + second
        )
        t += "\n" + ("" if arm in ("writing", "both") else writing) + other
        assert q.prompt(data, arm) == q.prior.TASK + "\n\n" + q.h.encode(
            {"工单": t, "初稿": data["初稿"]}
        )
    assert data["工单"] == ticket


def test_missing_or_ambiguous_fields_fail_closed():
    for text in (
        "",
        "not measured",
        q.HEADER + "下单 5 次，失败 0 次。",
        q.HEADER + "\n" + q.HEADER,
    ):
        with pytest.raises(ValueError):
            q.remove_stats(text)
        with pytest.raises(ValueError):
            q.remove_writing(text)


def test_two_repeats_and_distinct_target_positions():
    assert Counter(q.target(k) for k in q.names()) == {2: 8, 3: 3, None: 5}
    assert Counter(tuple(v) for v in q.design().values()) == Counter(
        (k, a, i) for k in q.names() for a in q.ARMS for i in (1, 2)
    )
