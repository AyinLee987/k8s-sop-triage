"""Later container lookups are optional local evidence, never an input to the decision."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_review_queue_cli import _files
from test_review_queue_outcomes import _notes
from test_table_container_evidence import _BASE, _query
from test_table_container_retry import _deployment, _failed
from test_tool_followup_receipts import _damage
from test_tool_localization_query import _raw

from scripts import review_outcomes, review_queue, trajectory_review
from triage import tool_outcome, tool_retry_context


def _check(*turns):
    raw = _raw(*turns)
    before = deepcopy(raw)
    view = tool_outcome.review(raw)
    row = review_queue.local_entry(raw)
    assert raw == before
    assert row.get("container_links") == view.get("container_links")
    core = deepcopy(row)
    core.pop("container_links", None)
    for hint in core["hints"]:
        hint.pop("next", None)
        hint.pop("after", None)
    assert core == review_queue.freeze(raw)
    return row, view, _notes(raw)[1]


@pytest.mark.parametrize("quantity", [1, 2])
def test_hints_can_share_a_snapshot_but_neither_call_was_retried(quantity):
    row, view, note = _check([_failed() for _ in range(quantity)], [_query()])
    assert view["later_calls"] == 0 and view["shared_calls"] == []
    (link,) = row["container_links"]
    assert link["for_calls"] == list(range(1, quantity + 1))
    assert all(h["next"]["route"] == "manual" and not h["after"]["links"] for h in row["hints"])
    assert note.count("- 跨工具补查　") == 1
    assert "按同工具统计，0 条关联到 0 次" in note and "0 次参数与修正稿一致" in note
    assert f"合并去重后，{quantity} 条提示关联到 1 次后续请求" in note
    assert "未找到符合条件" not in note and "不能指认" in note


def test_two_snapshots_and_a_same_tool_reduction_cover_one_source_without_merging_evidence():
    reduced = _deployment("SYNTH_1:.metadata.name,IMG_A:.spec.template.spec.containers[0].image", count=1)
    row, view, note = _check([_failed()], [reduced], [_query()], [_query(rows=[])])
    assert [s["objects"] for s in row["container_links"]] == [1, 0]
    assert view["later_calls"] == 1 and len(row["hints"][0]["after"]["links"]) == 1
    assert "合并去重后，1 条提示关联到 3 次后续请求" in note
    assert note.count("- 跨工具补查　") == 2 and "空列表" in note and "去掉了问题列" in note


def test_positions_are_local_and_same_numbers_from_different_runs_count_separately():
    raw = _raw([_failed()], [_query()])
    _, note = _notes(raw, deepcopy(raw))
    assert "合并去重后，2 条提示关联到 2 次后续请求" in note
    assert "[FL01-r1.json #2](#fl01-r1json)" in note and "[FL02-r1.json #2](#fl02-r1json)" in note


def test_snapshot_drift_never_changes_first_decisions_or_priority():
    data = []
    for q in (_query(), _query(rows=[]), _query(rows=[{**_BASE, "containers": []}])):
        row, _, _ = _check([_failed()], [q])
        data.append((row.pop("container_links"), row))
    assert data[0][1] == data[1][1] == data[2][1]
    assert len({json.dumps(v[0]) for v in data}) == 3
    raw = _raw([_failed()], [_query()])
    _damage(raw, 2, "result.name")
    assert review_queue.local_entry(raw) == data[0][1]


@pytest.mark.parametrize("mismatch", ["turn", "visible_from", "code", "issued", "call"])
def test_shared_link_drops_the_mismatched_source_and_preserves_the_other(mismatch, monkeypatch):
    raw = _raw([_failed(), _failed()], [_query()])
    outcome = tool_outcome.review(raw)
    original = deepcopy(outcome["container_links"])
    outcome["rows"][0][mismatch] = "private-conflict"
    monkeypatch.setattr(tool_outcome, "review", lambda _: outcome)
    row = review_queue.local_entry(raw)
    assert row["container_links"][0]["for_calls"] == [2]
    assert outcome["container_links"] == original
    assert row["hints"][0]["after"]["evidence_state"] == "unavailable"
    _, note = _notes(raw)
    assert "表格 #2，jq 查询 #3" in note and "调用 1，轨迹或回执不足" in note


def test_unconfirmed_hints_have_no_own_or_shared_snapshot():
    raw = _raw([_failed()], [_query()])
    hints = review_queue.freeze(raw)["hints"]
    hints[0]["confirmed"] = False
    assert not review_outcomes.attach(raw, hints)
    assert "after" not in hints[0]


def test_only_private_queue_files_change_and_the_summary_anchor_has_a_destination(tmp_path, monkeypatch):
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(_raw([_failed()], [_query()])), encoding="utf8")
    monkeypatch.setattr(trajectory_review.uuid, "uuid4", lambda: SimpleNamespace(hex="0" * 32))
    for mode in (True, False):
        trajectory_review.prepare(path, tmp_path / str(mode), review_queue=mode)
    actual = _files(tmp_path / "True")
    text = actual.pop("local/queue.md").decode("utf8")
    data = json.loads(actual.pop("local/queue.json"))
    assert data["priority"] == 1 and data["rows"][0]["container_links"][0]["call"] == 2
    assert "[trace.json #2](#tracejson)" in text and "### [trace.json](" in text
    assert actual == _files(tmp_path / "False")


@pytest.mark.parametrize("mode", ["missing", "masked", "truncated", "missing_archive"])
def test_absent_later_evidence_never_reaches_the_earlier_decision(mode):
    raw = _raw([_failed()], [_query()])
    history = raw["messages"]
    cut = [i for i, m in enumerate(history) if m["role"] == "assistant"][1]
    decision = tool_retry_context.at_decision(history[:cut])
    assert decision[(1, 1, 2, "columns")] == {"route": "manual"}
    original = review_queue.local_entry(raw)
    assert original["container_links"][0]["second_visible"] == 1
    if mode == "missing":
        del history[cut + 1]
    elif mode == "masked":
        history[cut + 1]["content"] = ""
    elif mode == "truncated":
        del history[cut + 1 :]
    else:
        raw["tool_calls"][1]["result"]["data"] = ""
    assert tool_retry_context.at_decision(history[:cut]) == decision
    current = review_queue.local_entry(raw)
    assert "container_links" not in current
    if mode == "missing_archive":
        assert current["hints"] == original["hints"]
    else:
        assert not current["hints"] and current["group"] == "invalid"
