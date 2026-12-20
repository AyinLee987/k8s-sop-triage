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


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("full", [True, False])
def test_show_subsequent_batches_without_counting_a_shared_lookup_twice(tmp_path, reverse, full):
    raw = _history(["table"], ["table", "jq"], [_control("table", rows=1)])
    if reverse:
        raw["tool_calls"].reverse()
    _, batch, _ = prepare_one(tmp_path, raw, review_queue=full)
    first, _, after = _page(batch).partition("### 此后发生了什么")
    assert "第 2 轮可见，共 1 项" in first and "label_selector" not in first
    assert "另有 2 项" in after and "第 3 轮新看到的工具问题" in after
    later, _, notes = after.partition("#### 各轮问题的后续对照")
    one, two, three, four = (4, 3, 2, 1) if reverse else (1, 2, 3, 4)
    assert later.index(f"归档 #{two}，") < later.index(f"归档 #{three}，")
    assert "先比较目标和范围" in later and "label_selector" in later
    assert "同类报错再次出现" not in later and "同类报错再次出现" in notes
    assert notes.count(f"事后对照　调用 {four} ") == 1
    assert notes.count("（发出序号 4）") == int(reverse)
    if not reverse:
        assert "（发出序号" not in notes
    assert f"对应原调用 {one}、{two}，参数与修正稿一致" in notes
    assert f"调用 {three}，未找到符合条件" in notes
    assert "不能证明问题已解决" in notes
    assert all(x not in after for x in ("private-", "tool_call_metadata=", ".metadata.name", "app=my-demo"))


def test_each_later_batch_is_stable_when_future_result_changes():
    def parts(rows):
        raw = _history(["table"], ["jq"], ["table"], [_control("table", rows=rows)])
        first, _, after = _decision(raw)
        groups, _, outcomes = after.partition("#### 各轮问题的后续对照")
        assert groups.index("第 3 轮新看到") < groups.index("第 4 轮新看到")
        return first, groups, outcomes

    before = parts(0)
    after = parts(1)
    assert before[:2] == after[:2]
    assert "返回空结果" in before[2] and "返回非空" in after[2]


def test_late_first_reply_is_grouped_by_its_arrival_not_archive_or_issue():
    raw = _history(["table"], ["jq"], [_control("jq", rows=1)])
    raw["messages"].insert(-1, raw["messages"].pop(3))
    first, _, after = _decision(raw)
    assert "归档 #2，第 2 轮发出" in first and "第 3 轮可见" in first
    assert "第 4 轮新看到" in after and "归档 #1，第 1 轮发出" in after
    assert "对应原调用 2，参数与修正稿一致" in after


def test_shared_container_snapshot_preserves_all_sources_once():
    from test_table_container_evidence import _query
    from test_table_container_retry import _failed
    from test_tool_localization_query import _raw

    first, _, after = _decision(_raw([_failed()], [_failed()], [_query()]))
    assert "跨工具补查" not in first
    assert after.count("跨工具补查") == 1 and "对照表格 #1、#2" in after
    assert "未找到符合条件" not in after and "不能指认" in after


@pytest.mark.parametrize("state", ["unsupported", "unavailable", "unknown"])
def test_unavailable_followup_cannot_turn_into_a_missing_action(state):
    row = queue.local_entry(_history(["table"], ["jq"]))
    row["hints"][1]["after"] = {"evidence_state": state, "links": []}
    after = queue.first_visible(row).partition("#### 各轮问题的后续对照")[2]
    assert "调用 1，未找到符合条件" in after
    assert "调用 2，未找到符合条件" not in after
    assert ("暂不支持目标字段核验" if state == "unsupported" else "跳过后续对照") in after
