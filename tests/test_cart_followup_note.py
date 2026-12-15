"""Check that follow-up evidence is private and uncertainty survives rendering."""

import json

from test_cart_followup import MS, event, failed, logs, record, result

from scripts.trajectory_review import prepare
from triage.cart_followup_note import markdown
from triage.reviewer import packet
from triage.trajectory import review


def test_review_exposes_only_the_source_rows_and_relative_times_locally(tmp_path):
    src, out = tmp_path / "incident.json", tmp_path / "out"
    raw = record(
        [logs(event(1_694_595, "placing order"), event(19 * MS, "order placed"), event(24_586_072, ms=22))],
        [logs(failed())],
    )
    src.write_text(json.dumps(raw), encoding="utf8")
    summary = prepare(src, out)
    assert summary["followup_notes"] == 1 and summary["baseline_edits"] == 0
    local = out / "local"
    index = json.loads((local / "index.json").read_bytes())
    (ticket,) = index
    data = json.loads((local / ticket / "followup.json").read_bytes())
    assert data["pairs"][0]["visible_from"] == 3
    text = (local / "followup.md").read_text(encoding="utf8")
    assert "发起下单 1.694595，#1 第 1 行" in text and "记录下单成功 19.000000，#1 第 2 行" in text
    assert "HTTP 500，#2 第 1 行" in text and "HTTP 200，24.586072" in text
    assert "仅凭返回码" in text and "实际订单包含什么" in text
    for value in ("private", "08:09", "2026-03", "session"):
        assert value not in text
    anonymous = json.loads((out / "packets" / f"{ticket}.json").read_bytes())
    assert anonymous == packet(review(raw), ticket)
    assert markdown(data) in (local / ticket / "review.md").read_text(encoding="utf8")


def test_completed_only_and_no_matches_cannot_be_read_as_direct_evidence():
    view = markdown(result(logs(failed(), event(10 * MS, status=500))))
    assert "仅推算开始 (1.000000, 2.000000]" in view
    assert "写日志延迟可忽略" in view and "发起下单 1." not in view
    assert "查订单和支付回执" in view
    view = markdown(result(logs(failed(), event(10 * MS, user="another"))))
    assert "排除其他会话 1 对" in view and "没有满足条件" in view
    assert "不能断定" in view and "| HTTP" not in view
