"""R280. Never modify observations or move ticket contents into the prompt."""

from collections import Counter

import pytest

from scripts import impact_feedback as s


def test_differences_are_local():
    x = {
        "工单": "用户反馈：商城页面明显变慢了，但没有报错；另外看到了故障。\n监控看到的用户侧情况：一笔失败。\n",
        "初稿": [{"cause": s.OLD}],
    }
    alt = s.added(x)
    assert s.OLD in x["工单"] and s.NEW not in x["工单"]
    assert (
        alt["初稿"] == x["初稿"]
        and alt["工单"].splitlines()[1:] == x["工单"].splitlines()[1:]
    )
    for mode in ("old", "added"):
        base = s.prompt(x, "base", mode)
        assert base == s.q.prompt(x if mode == "old" else alt, "full")
        assert s.prompt(x, "source", mode).replace("\n" + s.RULE, "") == base
    assert not any(
        w in s.RULE for w in ("拒卡", "支付", "失败", "慢", "paymentservice")
    )


@pytest.mark.parametrize(
    "t",
    [
        "",
        "用户反馈：页面慢。\n监控：但没有报错",
        "用户反馈：但没有报错\n用户反馈：其它",
        "用户反馈：但没有报错，但没有报错",
    ],
)
def test_ambiguous_fields(t):
    with pytest.raises(ValueError):
        s.added({"工单": t})


def test_crossover():
    jobs = s.design()
    expected = Counter(
        (k + "_" + m, a, r)
        for k in s.q.names()
        for m in (("old", "added") if s.q.target(k) else ("old",))
        for a in s.ARMS
        for r in (1, 2)
    )
    assert Counter(tuple(v) for v in jobs.values()) == expected
    assert len(jobs) == 108
