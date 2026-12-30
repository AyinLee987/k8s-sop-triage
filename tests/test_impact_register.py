"""Only an enumerated setting reaches the second step; no quote becomes a task."""

from collections import Counter

import pytest

from scripts import impact_register as q

OLD = "用户反馈：慢，但没有报错。\n监控：出现下单失败。"
NEW = OLD.replace("但没有报错", "也出现了下单失败")


def test_prior_decision_must_be_anchored_in_the_feedback():
    assert q.reference(OLD) == "no" and q.reference(NEW) == "yes"
    for k, t, quote in (("yes", NEW, "下单失败"), ("no", OLD, "没有报错")):
        result = q.parse(t, {"value": k, "quote": quote})
        i, n = result["span"]
        assert q.feedback(t)[i : i + n] == quote and result["explicit"]
    assert not q.parse(OLD, {"value": "yes", "quote": "没有报错"})["explicit"]
    assert not q.parse(OLD, {"value": "no", "quote": "报错"})["explicit"]
    assert q.parse(OLD, {"value": "unclear", "quote": ""})["span"] == []
    with pytest.raises(ValueError):
        q.parse(OLD, {"value": "yes", "quote": "下单失败"})


@pytest.mark.parametrize(
    "value,text", [("unclear", "没有报错"), ("no", ""), ("other", "慢"), ("yes", False)]
)
def test_invalid_claim(value, text):
    with pytest.raises(ValueError):
        q.parse(OLD, {"value": value, "quote": text})


def test_pair_and_null():
    packet = {"工单": OLD, "初稿": [{"cause": "下单失败"}]}
    expected = q.last.prompt(packet, "base", "old")
    assert q.prompt(packet, "plain") == expected
    a, b = (q.prompt(packet, k) for k in q.VALUES)
    assert a.replace("下单失败不在", "下单失败也在") == b
    assert all(v.endswith(q.h.encode(packet)) for v in [a, b, expected])


def test_same_ticket_uses_one_registered_bit_per_repetition():
    slots = q.availability()
    assert Counter(slots.values()) == Counter(
        {
            "FV08_old": 3,
            "FV08_added": 3,
            "FL09_old": 8,
            "FL09_added": 8,
            **{k + "_old": 1 for k in q.last.q.CHECKS},
        }
    )
    jobs = q.design(slots, q.ARMS, q.SEED + 1)
    assert len(jobs) == 162 and len(set(tuple(v) for v in jobs.values())) == 162
