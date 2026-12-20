"""The first location must survive even if later evidence cannot be bound."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_metadata_rows import _origin
from test_endpoint_query import BAD_IP, IP, query
from test_incident_chat import _chat, _through_receiver
from test_incident_drift_evidence import _history
from test_tool_localization_query import _raw
from test_trajectory_draft import save

from scripts import incident_drift as review
from scripts import incident_drift_audit as audit
from scripts import review_queue

TITLE = "## 后续还要核对的工具请求"


def page(raw):
    original = deepcopy(raw)
    entry = review_queue.local_entry(raw)
    text = review.overview(raw, entry, review_queue.first_visible(entry))
    assert raw == original
    return text


def test_receiver_keeps_prior_tool_ids_on_repeated_invalid_times(tmp_path):
    raw = _history([_time(), _time()], [_time()])
    raw["messages"][3:5] = reversed(raw["messages"][3:5])
    _, text = _through_receiver(tmp_path, _chat(raw))
    early, other = text.split(TITLE)
    assert "发出 #1" in early and "发出 #2" in early
    assert "第 2 轮发出 #3" in other and "归档 #1" in other
    assert "第 2 轮已见发出 #1、#2 的同字段时间报错" in other
    assert "不要直接删掉时间条件" in other
    assert not any(x in other for x in ("private-", "Unknown string format", "tool_call_id"))


def test_does_not_duplicate_earlier_checklist():
    raw = _history([query(IP, err=BAD_IP)], [_time()])
    entry = review_queue.local_entry(raw)
    before = review_queue.first_visible(entry)
    assert before and page(raw).startswith(before)
    assert "发出 #2" in page(raw).split(TITLE)[1]
    assert TITLE not in page(_raw([_origin()], [query(IP, err=BAD_IP)]))


@pytest.mark.parametrize("issue", ["wrong_status", "tampered", "exception"])
def test_bad_supplement_never_drops_first_or_promotes_a_sibling(issue, monkeypatch):
    raw = _history([_origin()], [_time(), _time()])
    if issue == "wrong_status":
        raw["tool_calls"][0]["result"]["status"] = "success"
    elif issue == "tampered":
        raw["tool_calls"][0]["result"]["data"] = "private-modification"
    else:

        def broken(*args):
            raise RuntimeError("private-error")

        monkeypatch.setattr(review, "_remaining", broken)
    text = page(raw)
    assert "第 1 轮发出 #1" in text and TITLE not in text and "private-" not in text


def test_never_truncate_in_the_middle_of_an_oversized_batch():
    full = [_time() for _ in range(13)]
    later = page(_history([_origin()], [_time()], full, [_time()])).split(TITLE)[1]
    assert "第 2 轮发出 #2" in later and "另有 2 批未展开" in later
    assert "第 3 轮发出" not in later and "第 4 轮发出" not in later
    assert "超过 12 项" in page(_history([_origin()], full, [_time()]))


def test_at_most_three_complete_batches_are_expanded():
    text = page(_history([_origin()], [_time()], [_time()], [_time(), _time()], [_time()]))
    later = text.split(TITLE)[1]
    assert "第 4 轮发出 #4" in later and "第 4 轮发出 #5" in later
    assert "第 5 轮发出 #6" not in later and "另有 1 批未展开" in later


@pytest.mark.parametrize("reverse", [False, True])
def test_only_supplement_changes_when_the_option_is_removed(tmp_path, reverse):
    raw = _history([_time()], [_time()])
    entry = review_queue.local_entry(raw)
    actions = []
    first = review.first_tools(raw, entry, remaining=actions)
    assert first and len(actions) == 1
    text = review._remaining(raw, actions, entry, review_queue.first_visible(entry))
    assert TITLE in text
    _, count = audit._compare_pages(
        save(tmp_path / "trace.json", raw), tmp_path, text, reverse, additional=True
    )
    assert count > 4
