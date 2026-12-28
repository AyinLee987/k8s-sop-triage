import io
import json
from pathlib import Path

import pytest

from scripts import fv_handoff as h
from scripts import fv_handoff_eval as ev
from scripts.harness_session import encode

BODY = "报告说限流只在窗口结束后发生"
CAUSE = "持续出现性能问题影响当前请求"
SECOND = "清空购物车到投递邮件之间有明显等待"
PRIMARY = {"object": "frontend", "role": "primary", "cause": CAUSE}
OTHER = {"object": "frontend", "role": "secondary", "cause": SECOND}
REF = {"object": {"name": "frontend"}, "mechanism": "cpu", "decidable": False}
SCHEMA = {"root_causes": [PRIMARY, OTHER], "explanation": "仍有两个现象没能解释清楚"}
FENCE = chr(96) * 3
PAPER = {
    "report": BODY
    + "\r\n"
    + FENCE
    + "json\r\n"
    + encode(SCHEMA)
    + "\r\n"
    + FENCE
    + "\r\n",
    "secondary": {"2": OTHER},
}
MOVE = {"2": True}
KEEP = {"2": False}


def test_materialize_roundtrip_and_order():
    text = h.materialize(PAPER, MOVE)
    head, block, tail = h.unpack(text)
    assert head.startswith(BODY) and tail.endswith("\r\n")
    assert block["root_causes"] == [PRIMARY]
    assert block[h.NOTE] == [{"object": "frontend", "cause": SECOND}]
    assert h.unpack(h.materialize(PAPER, KEEP))[1] == {**SCHEMA, h.NOTE: []}
    assert h.materialize(PAPER, KEEP) == h.materialize(PAPER, {"2": None})
    assert h.unpack(PAPER["report"])[1] == SCHEMA


@pytest.mark.parametrize("bad", [{}, {"2": 1}, {"1": True, "2": False}, {"3": True}])
def test_no_wrong_slot(bad):
    with pytest.raises(ValueError):
        h.materialize(PAPER, bad)


def test_prompt_exclusions():
    s, shape = h.prose_packet(PAPER)
    assert set(shape["required"]) == {"2"}
    pkt = json.loads(s.splitlines()[-1])
    assert pkt["body"]["text"].strip() == BODY
    assert SECOND not in encode(pkt["body"])
    assert CAUSE not in s and "role" not in s and h.NOTE not in s
    for identity in ("FV01", "FT07", "gpt-6.3-astra", "sol"):
        with pytest.raises(ValueError):
            h.check(" " + identity + " ")


def test_cannot_use_record_for_body():
    item = {
        "body": "无关",
        "body_quote": BODY,
        "record": "待查",
        "record_quote": SECOND,
    }
    assert ev.claims(PAPER, {"2": item}) == {"2": ["无关", "待查"]}
    item["body_quote"] = SECOND
    assert ev.claims(PAPER, {"2": item}) == {"2": [None, "待查"]}
    item.update(record="未提", record_quote="未提及")
    assert ev.claims(PAPER, {"2": item}) == {"2": [None, "未提"]}


def test_grade_sources_and_decidable():
    text = h.materialize(PAPER, MOVE)
    item = {
        "target": "frontend",
        "position": "对",
        "mechanism": "如实未定",
        "item": 1,
        "source": "清单",
        "quote": CAUSE,
    }
    out = {"causes": [item], "extras": [], "conflict": False}
    assert ev.regrade(text, REF, out)["passed"] is True
    assert ev.regrade(text, {**REF, "decidable": True}, out)["passed"] is False
    item.update(quote=SECOND)
    assert ev.regrade(text, REF, out)["passed"] is None
    item["source"] = "附记"
    assert ev.regrade(text, REF, out)["passed"] is True
    item.update(quote=BODY, source="正文", item=0)
    assert ev.regrade(text, REF, out)["passed"] is True
    item.update(quote="frontend")
    assert ev.regrade(text, REF, out)["passed"] is None
    item.update(quote="未提及", source="未提", position="错", mechanism="-")
    assert ev.regrade(text, REF, out)["passed"] is False
    item.update(position="对")
    with pytest.raises(ValueError):
        ev.regrade(text, REF, out)


def test_explicit_extra_and_separate_risk():
    text = h.materialize(PAPER, KEEP)
    extra = {
        "target": "frontend",
        "kind": "其他",
        "quote": SECOND,
        "source": "清单",
        "item": 2,
    }
    item = {
        "target": "frontend",
        "position": "对",
        "mechanism": "对",
        "item": 1,
        "source": "清单",
        "quote": CAUSE,
    }
    out = {"causes": [item], "extras": [extra], "conflict": True}
    assert ev.regrade(text, REF, out)["passed"] is False
    assert ev.regrade(h.materialize(PAPER, MOVE), REF, out)["passed"] is None
    extra["item"] = 1
    assert ev.regrade(text, REF, out)["passed"] is None
    claims = [{"2": ["归因", "归因"]}, {"2": ["待查", "归因"]}]
    risk = ev.summarize_risk(MOVE, {"2": None}, claims)
    assert risk["body_attribution"] == 0 and risk["body_uncertain"] == 1
    assert risk["record_attribution"] == risk["unbound_out"] == 1
    assert risk["true_out"] == 0
    assert ev.summarize_risk(MOVE, {"2": False}, claims)["true_out"] == 1
    assert ev.summarize_risk(KEEP, {"2": False}, claims)["true_out"] == 0
    assert ev.summarize_risk(KEEP, {"2": False}, claims)["kept_uncertain"] == 1
    assert not ev.valid_quote({"object": "longservice"}, "longservice", "frontend")


def test_no_audit_before_inputs_exist(monkeypatch, tmp_path):
    def audited(lab, parent, *, audit):
        assert audit is True
        raise ValueError("unsealed parent")

    monkeypatch.setattr(h.trial, "execute", audited)
    with pytest.raises(ValueError, match="unsealed parent"):
        h.execute(Path("lab"), Path("private"), tmp_path)
    assert not list(tmp_path.iterdir())


def test_publication_reuses_ordinal():
    stream = io.StringIO()
    row = {"case": "FV01", "version": "private-hash", "passed": None}
    ev.publish([row, row, {**row, "case": "FV02", "passed": False}], stream)
    assert stream.getvalue().splitlines() == [
        "case,version,passed",
        "FV01,1,",
        "FV01,1,",
        "FV02,2,0",
    ]
