import json
from pathlib import Path

import pytest

from scripts import handoff_route_trial as t

PAPER = {
    "report": "用户下单后等待收到收据，具体位置无法定位",
    "ticket": "故障时间内下单请求普遍慢",
    "secondary": {"2": {}, "3": {}},
}
VALID = {
    "report_quote": PAPER["report"],
    "ticket_quote": PAPER["ticket"],
    "reason": "材料不足",
    "boundary_quote": "用户下单后等待收到收据",
    "next_probe": "分别获取付款结束与收据开始处理时刻",
    "has_probe": True,
}


@pytest.mark.parametrize(
    ("impact", "source", "action"),
    [
        ("no", "object", "history"),
        ("yes", "object", "keep"),
        ("yes", "interval", "wait"),
        ("unknown", "interval", "human"),
        ("yes", "unclear", "human"),
    ],
)
def test_reference_rules(impact, source, action):
    assert (
        t.interpret(dict(VALID, impact=impact, source=source), PAPER, "facts") == action
    )


@pytest.mark.parametrize(
    ("bad", "other"),
    [
        ("boundary_quote", "边界没有在工单内实际出现"),
        ("has_probe", False),
        ("next_probe", "未知"),
    ],
)
def test_no_wait_without_a_specific_probe(bad, other):
    v = {**VALID, bad: other}
    assert t.interpret(dict(v, decision="wait"), PAPER, "standard") is None
    assert (
        t.interpret(dict(v, impact="yes", source="interval"), PAPER, "facts") == "human"
    )


def test_blind_materials():
    a, sa = t.packet(PAPER, "standard")
    b, sb = t.packet(PAPER, "split")
    f, sf = t.packet(PAPER, "facts")
    assert t.SPLIT in b and t.SPLIT not in a and t.SPLIT not in f
    assert sa == sb != sf
    assert "decision" not in sf["properties"]["2"]["properties"]
    assert a.splitlines()[-1] == b.splitlines()[-1] == f.splitlines()[-1]
    assert list(json.loads(a.splitlines()[-1])) == ["ticket", "report", "indices"]
    assert (
        t.interpret(
            {**VALID, "decision": "history", "ticket_quote": "wrong"}, PAPER, "split"
        )
        is None
    )
    assert t.interpret({**VALID, "decision": "keep"}, PAPER, "split") == "keep"
    assert t.interpret({**VALID, "decision": "wait"}, PAPER, "standard") == "wait"


def test_facts_always_frozen_before_actions(tmp_path, monkeypatch):
    papers = {("sample", str(i)): PAPER for i in range(15)}
    plan = t.design(papers)
    assert plan == t.design(papers)
    assert list(map(len, plan["jobs"])) == [15, 15, 30, 30]
    assert all(j[2] == "facts" for group in plan["jobs"][:2] for j in group)
    assert all(j[2] in t.ARMS for group in plan["jobs"][2:] for j in group)
    monkeypatch.setattr(t, "corpus", lambda lab: papers)
    with pytest.raises(ValueError, match="incomplete stage"):
        t.execute(Path("archive"), tmp_path)
    assert not list(tmp_path.iterdir())
