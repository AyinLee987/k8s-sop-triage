"""First visibility is determined without selecting on later success."""

from copy import deepcopy

import pytest
from test_coach_experiment import _plain, tagged
from test_coach_log_receipts import _parts
from test_diagnosis_draft import answer, early
from test_incident_overview import _page
from test_query_arguments_history import _control, _history
from test_trajectory_draft import load, prepare_one

from scripts import review_queue as queue


def _decision(raw):
    row = queue.local_entry(raw)
    before = deepcopy(row)
    text = queue.first_visible(row)
    assert before == row
    return text.partition("### 此后发生了什么")


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("full", [True, False])
def test_keep_all_earliest_siblings_and_isolate_later_repair(tmp_path, reverse, full, monkeypatch):
    raw = _plain()
    if reverse:
        raw["tool_calls"].reverse()
    calls = []
    original = queue.local_entry

    def count(record):
        calls.append(1)
        return original(record)

    monkeypatch.setattr(queue, "local_entry", count)
    src, batch, _ = prepare_one(tmp_path, raw, review_queue=full)
    assert calls == [1] and load(src) == raw
    assert (batch / "local/queue.json").exists() == full
    text = _page(batch)
    first, _, after = text.partition("### 此后发生了什么")
    assert "第 2 轮可见，共 3 项" in first and first.count("发出序号") == 3
    for i in range(1, 4):
        label = 5 - i if reverse else i
        assert f"归档 #{label}，第 1 轮发出，发出序号 {i}" in first
    assert "参数与修正稿一致" not in first and "参数与修正稿一致" in after
    assert ("调用 1 在第 2 轮发出" if reverse else "调用 4 在第 2 轮发出") in after
    assert all(
        k not in text
        for k in ("private-id", "shippingservice-x", "app=my-demo", "tool_call_metadata=", ".metadata.name")
    )


def test_distinct_later_outcomes_cannot_prioritize_a_different_earlier_issue():
    first, _, positive = _decision(_history(["table"], [_control("table", rows=1)]))
    control, _, later = _decision(_history(["table"], ["jq"]))
    assert first == control and "filter_pattern" in first and "label_selector" not in first
    assert "参数与修正稿一致" in positive
    assert "未找到符合条件" in later and "另有 1 项" in later


def test_delayed_arrival_is_not_visible_in_the_intervening_turn():
    raw = _history(["jq"], [_control("table")])
    raw["messages"].insert(-1, raw["messages"].pop(3))
    first, _, _ = _decision(raw)
    assert "第 3 轮可见" in first and "第 1 轮发出" in first


@pytest.mark.parametrize("damage", ["compacted", "terminal", "receipt", "assignment", "count"])
def test_missing_replay_guarantees_cannot_promote_a_sibling(damage):
    raw = _plain()
    if damage == "compacted":
        raw["num_compactions"] = 1
    elif damage == "terminal":
        raw["finish_reason"] = "length"
    elif damage == "receipt":
        _parts(raw)["result"]["role"] = "private-damage"
    elif damage == "assignment":
        raw = tagged()
    else:
        raw["num_llm_calls"] = False
    assert not _decision(raw)[0]


def test_valid_tool_decisions_do_not_authorize_malformed_answers(tmp_path):
    raw = _plain()
    raw["finish_reason"] = "stop"
    raw["result"] = raw["messages"][-1]["content"] = answer(early())
    _, batch, path = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert "本轮只能核查工具记录" in text and "暂缓生成局部修订" in text
    assert not path.exists()
