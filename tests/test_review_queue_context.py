"""A confirmed local warning gets only the context available at its first decision."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import KEY, MODE, _plain, tagged
from test_coach_log_receipts import _parts
from test_log_arguments import broken
from test_log_filter_guard import CONFLICT, EXCLUDE, INCLUDE
from test_query_arguments_history import _control, _history
from test_query_comparison import entry
from test_table_columns import _REPAIRED, _service, _table
from test_tool_localization_query import _raw

from scripts import review_queue as queue
from triage import tool_retry_context


def _local(raw):
    before = deepcopy(raw)
    row = queue.local_entry(raw)
    assert raw == before
    old = deepcopy(row)
    for h in old["hints"]:
        assert ("next" in h) == h["confirmed"]
        h.pop("next", None)
        assert ("after" in h) == h["confirmed"]
        h.pop("after", None)
    assert old == queue.freeze(raw)
    note = queue.markdown(queue.build([dict(row, source="FL01-r1.json", ticket="0" * 32)]))
    assert note.count("当时下一步") == sum(h["confirmed"] for h in row["hints"])
    text = note + json.dumps(row, ensure_ascii=False)
    for token in ("private", "tool_call", ".metadata", "app=my-demo", "boutique", INCLUDE, EXCLUDE):
        assert token not in text
    return row["hints"], note


@pytest.mark.parametrize(
    "state,route",
    [
        (None, "review_preview"),
        ("empty", "inspect_reply"),
        ("nonempty", "inspect_reply"),
        ("pending", "wait"),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_one_warning_with_different_past_evidence(state, route, reverse):
    prior = entry() if not state else _table("services", _REPAIRED, count=int(state != "empty"))
    raw = _raw([prior], [_service()], [_table("services", _REPAIRED, count=1)], [entry()])
    if state == "pending":
        messages = raw["messages"]
        messages.insert(-1, messages.pop(3))
    if reverse:
        raw["tool_calls"].reverse()
    (hint,), note = _local(raw)
    assert hint["call"] == (3 if reverse else 2)
    assert (hint["issued"], hint["turn"], hint["visible_from"]) == (2, 2, 3)
    assert hint["action"] == "preview" and hint["next"]["route"] == route
    assert hint["next"]["links"] == ([{"issued": 1, "turn": 1, "state": state}] if state else [])
    assert ("第 1 轮发出序号 1" in note) is bool(state)
    assert "第 3 轮发出序号 3" not in note


def test_log_filter_check_stays_in_force_when_the_other_tool_receipts_are_reordered():
    raw = _plain()
    raw["messages"][2]["tool_calls"][2]["function"]["arguments"] = broken(CONFLICT)
    raw["tool_calls"].reverse()
    hints, note = _local(raw)
    assert [(h["call"], h["next"]["route"]) for h in hints] == [
        (4, "review_preview"),
        (3, "review_preview"),
        (2, "check_log_filter"),
    ]
    assert hints[-1]["filter_warning"] and "核对日志筛选 1 项" in note


def test_shared_and_filtered_drafts_keep_their_separate_warnings():
    hints, note = _local(_raw([_service(), _service()], [_service(pattern="private-expression")]))
    assert [h["next"]["route"] for h in hints] == ["compare_previews", "compare_previews", "check_filter"]
    assert hints[-1]["next"]["text_filter"] and hints[-1]["text_filter"]
    assert "比较同批草稿 2 项" in note and "核对整行筛选 1 项" in note


def test_no_advice_for_an_unconfirmed_hint_or_an_experiment():
    raw = _plain()
    _parts(raw)["result"]["role"] = "private-conflict"
    hints, note = _local(raw)
    assert len(hints) == 3 and "next" not in hints[-1] and "尚未核实" in note
    for bad in (tagged() | {KEY: MODE}, {"record_only": True}):
        hints, note = _local(bad)
        assert not hints and "按提示首次可见时统计" not in note


def test_unavailable_context_keeps_the_origins_without_guessing(monkeypatch):
    def invalid(messages):
        raise ValueError("private-damage")

    monkeypatch.setattr(tool_retry_context, "at_decision", invalid)
    hints, note = _local(_plain())
    assert len(hints) == 3 and all(h["next"] == {"route": "unknown"} for h in hints)
    assert "状态未核实 3 项" in note


def test_a_delayed_argument_warning_is_joined_at_the_reply_not_the_send():
    raw = _history(["jq"], [_control("table")])
    messages = raw["messages"]
    messages.insert(-1, messages.pop(3))
    (hint,), _ = _local(raw)
    assert hint["visible_from"] == 3 and hint["issued"] == 1 and hint["next"]["route"] == "review_preview"
