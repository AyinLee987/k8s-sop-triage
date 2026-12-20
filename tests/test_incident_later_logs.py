"""A later error can have its own evidence without changing the original handoff."""

from copy import deepcopy
from unittest.mock import patch

import pytest
from test_decision_log_time import _END, _START, _time
from test_drift_after_time import _open
from test_drift_metadata_rows import _origin
from test_drift_prefix_logs import _later
from test_incident_chat import _chat, _through_receiver
from test_incident_drift_additional import TITLE, page
from test_incident_drift_evidence import _history
from test_trajectory_draft import save

from scripts import incident_drift as review
from scripts import incident_drift_audit as audit
from scripts import review_queue

_LOGS = review._LATER_LOGS


def test_receiver_gives_each_later_source_its_own_comparison_and_counts_the_page_once(tmp_path):
    raw = _history([_origin()], [_time(), _time(_START)], [_open()])
    raw["messages"][5:7] = reversed(raw["messages"][5:7])
    saved, text = _through_receiver(tmp_path, _chat(raw))
    assert saved["tool_calls"] == raw["tool_calls"]
    before, after = text.split(_LOGS)
    assert TITLE in before and "第 2 轮发出 #2" in before and "第 2 轮发出 #3" in before
    assert after.count("同名 Pod 日志展示 1/1 行") == 1
    assert "发出 #4（归档 #1，第 4 轮可见）" in after
    a, b = [line for line in after.splitlines() if "对照发出" in line]
    assert "#2" in a and "保留了原起点" in a
    assert "#3" in b and "撤掉了原终点" in b
    assert "无法确认时间覆盖" in after and "不能证明 Agent 主动纠错" in after
    assert not any(s in after for s in ("private-", "tool_call_id", "2025-", "other text"))


def test_primary_and_later_batch_share_one_page_and_original_text_stays_byte_identical():
    raw = _history([_time()], [_time(_START)], [_open()])
    with audit._without_remaining():
        first = page(raw)
    text = page(raw)
    assert text.startswith(first)
    assert text.count("同名 Pod 日志展示") == 1
    after = text.split(_LOGS)[1]
    assert "见上方发出 #3" in after and "对照发出 #2" in after and "撤掉了原终点" in after
    with patch.object(review, "_followup", return_value=""):
        second = page(raw).split(_LOGS)[1]
    assert "见上方" not in second and second.count("同名 Pod 日志展示") == 1


@pytest.mark.parametrize("error", ["status", "body", "exception"])
def test_unverified_tied_page_removes_only_the_new_evidence(error, monkeypatch):
    raw = _history([_origin()], [_time()], [_later(), _later()])
    before, after = page(raw).split(_LOGS)
    assert after.count("同名 Pod 日志展示") == 2
    result = raw["tool_calls"][0]["result"]
    if error == "status":
        result["status"] = "no_data"
    elif error == "body":
        result["data"] += "untrusted"
    else:
        old = review._links

        def fail(*args, **kwargs):
            if kwargs.get("first_log_rows_only"):
                raise ValueError("untrusted")
            return old(*args, **kwargs)

        monkeypatch.setattr(review, "_links", fail)
    assert page(raw) == before.rstrip() + "\n"


def test_later_first_text_match_is_out_of_scope_and_cannot_displace_an_earlier_nonempty_page():
    raw = _history([_origin()], [_time({**_END, "filter": "other text"})], [_later(filter=None)], [_later()])
    raw["messages"][7]["content"] = raw["messages"][7]["content"].replace("other text", "different")
    saved = raw["tool_calls"][1]["result"]
    saved["data"] = saved["data"].replace("other text", "different")
    text = page(raw)
    after = text.split(_LOGS)[1]
    assert "发出 #3（归档 #2" in after and "0 行符合原文字条件" in after
    assert "发出 #4" not in after
    raw["tool_calls"][0]["result"]["data"] += "later damage"
    assert page(raw) == text


def test_a_same_batch_query_cannot_become_evidence_for_its_sibling():
    raw = _history([_origin()], [_time(), _later()])
    assert _LOGS not in page(raw)
    raw = _history([_origin()], [_time(), _later()], [_later()])
    later = page(raw).split(_LOGS)[1]
    assert "发出 #4" in later and "发出 #3" not in later


def test_limits_and_preexisting_hints_also_apply_to_new_links():
    raw = _history([_origin()], [_time()], [_time()], [_time()], [_time()], [_later()])
    extra = page(raw).split(_LOGS)[1]
    assert "对照发出 #5" not in extra and extra.count("对照发出") == 3
    assert _LOGS not in page(_history([_origin()], [_time() for _ in range(13)], [_later()]))
    entry = review_queue.local_entry(raw)
    rest = []
    review.first_tools(raw, entry, remaining=rest)
    with_hint = deepcopy(entry)
    with_hint["hints"] = [{"issued": 2, "turn": 2}]
    later = review._remaining(raw, rest, with_hint, "old").split(_LOGS)[1]
    assert "对照发出 #2" not in later and later.count("对照发出") == 3


@pytest.mark.parametrize("shared", [False, True])
def test_verify_page_coordinates_and_published_files(tmp_path, shared):
    raw = _history([_time() if shared else _origin()], [_time()], [_later()])
    entry = review_queue.local_entry(raw)
    rest = []
    first = review.first_tools(raw, entry, remaining=rest)
    orig = review_queue.first_visible(entry)
    primary = review._addition(first, entry, orig)
    shown = {3} if shared else set()
    more = review._remaining(raw, rest, entry, orig, shown=shown)
    result = audit._check_additional(raw, entry, first, primary, orig, more, shown_logs=shown)
    assert result["extra_time_hits"] == result["extra_time_links"] == 1
    assert result["extra_time_pages"] == int(not shared)
    with pytest.raises(ValueError):
        audit._check_additional(
            raw, entry, first, primary, orig, more.replace("发出 #3", "发出 #5"), shown_logs=shown
        )
    _, count = audit._compare_pages(
        save(tmp_path / "trace.json", raw), tmp_path, more, shared, additional=True
    )
    assert count > 4
