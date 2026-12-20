"""Drive follow-up text through the single-record publisher, separate from the original decision."""

import pytest
from test_decision_log_time import _END, _time
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_prefix_logs import _later
from test_drift_revision_notes import _other
from test_incident_chat import _chat, _through_receiver
from test_incident_drift_evidence import _history
from test_incident_overview import _page as overview
from test_trajectory_draft import prepare_one, save

from scripts import incident_drift as subject
from scripts import incident_drift_audit as audit
from scripts import review_queue

_TITLE = "### 后查取到了什么"


def _render(tmp_path, raw):
    _, batch, _ = prepare_one(tmp_path, raw)
    return overview(batch)


def test_receiver_distinguishes_another_field_from_a_later_nonblank_value(tmp_path):
    raw = _history([_origin()], [_other()], [_page([_ROW])])
    saved, text = _through_receiver(tmp_path, _chat(raw))
    assert _TITLE in text
    assert text.index("没有选取 ReplicaSet 发布序号") < text.index("发布序号在 1 行中有 1 行非空")
    assert "发出 #2（归档 #2，第 3 轮可见）" in text and "发出 #3（归档 #1，第 4 轮可见）" in text
    assert "不能确认前后是同一批对象" in text
    assert all(x not in text for x in ("7654321", "private-a", "deployment.kubernetes.io", "tool_call_id"))
    assert saved["tool_calls"] == raw["tool_calls"]


def test_one_page_compares_each_filter_separately(tmp_path):
    raw = _history([_time(), _time({**_END, "filter": None})], [_later()])
    text = _render(tmp_path, raw).split(_TITLE)[1]
    assert text.count("同名 Pod 日志展示 1/1 行") == 1
    assert "对照发出 #1 的原请求。展示行中 1 行符合原文字条件" in text
    assert "对照发出 #2 的原请求。原请求未设文字筛选" in text
    assert "无法确认时间覆盖" in text and "同名不保证是同一实例" in text


@pytest.mark.parametrize("change", ["no_data", "error", "tamper", "exception"])
def test_later_failure_does_not_withdraw_or_change_the_original_position(tmp_path, monkeypatch, change):
    raw = _history([_time()], [_later()])
    entry = review_queue.local_entry(raw)
    first = subject._addition(subject.first_tools(raw, entry), entry, "")
    assert first
    if change == "exception":

        def broken(*args):
            raise RuntimeError("private failure")

        monkeypatch.setattr(subject, "_links", broken)
    elif change == "tamper":
        raw["tool_calls"][0]["result"]["data"] += "tamper"
    else:
        raw["tool_calls"][0]["result"]["status"] = change
    text = _render(tmp_path, raw)
    assert first in text
    assert _TITLE not in text and "private failure" not in text


@pytest.mark.parametrize("reverse", [True, False])
def test_pair_with_previous_release_includes_the_same_primary_pointer(tmp_path, reverse):
    raw = _history([_origin()], [_other()], [_page([_ROW])])
    source = save(tmp_path / "trace.json", raw)
    entry = review_queue.local_entry(raw)
    later = subject._followup(raw, subject.first_tools(raw, entry), entry, "")
    assert _TITLE in later
    _, count = audit._compare_pages(source, tmp_path, later, reverse, followup=True)
    assert count > 4
    for side in ("before", "after"):
        assert "先核对第 1 轮" in overview(tmp_path / side)
