"""A later matching log page stays on the checklist even when it is a different event."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED, SECRET, broken
from test_tool_followup_log import _PRIVATE, example
from test_tool_localization_query import _raw, _table

from triage import tool_checklist as checklist


def _one(raw):
    before = deepcopy(raw)
    view = checklist.inspect(raw)
    assert before == raw and view["state"] == "ready"
    text = checklist.markdown(view)
    encoded = text + json.dumps(view)
    for term in (
        _PRIVATE,
        SECRET,
        FIXED["pod_name"],
        FIXED["start_time"],
        "tool_call_id",
        "LOG QUERY METADATA",
    ):
        assert term not in encoded
    [row] = view["rows"]
    return row, text


@pytest.mark.parametrize("key", ["filter", "start_time", "end_time"])
def test_an_exactly_equal_request_still_needs_event_verification(key):
    raw = example(first=broken(key=key))
    report = checklist.inspect(raw)
    assert not report["first_preview"]
    row, text = _one(raw)
    assert row["field"] == key
    assert row["action"] == "verify" and row["edits"] == ["quote_value"]
    assert "核实目标" in text and "同样参数可能返回另一条记录" in text
    changed = json.loads(json.dumps(raw).replace(_PRIVATE, "different-event"))
    assert checklist.inspect(changed) == report


@pytest.mark.parametrize("patch", [{"limit": 60}, {"end_time": "2025-01-01T00:01:04Z"}, {"filter": "other"}])
def test_changed_scopes_keep_the_original_edit_and_report_only_field_names(patch):
    raw = example(patch)
    row, text = _one(raw)
    assert row["action"] == "preview" and row["status"] == "changed"
    assert row["edits"] == ["quote_value"] and checklist.inspect(raw)["first_preview"] == [1]
    assert "另改 " + next(iter(patch)) in text
    assert str(next(iter(patch.values()))) not in text


def test_missing_value_is_not_invented_from_a_followup():
    raw = example({"limit": 60}, first=broken(replacement=""))
    row, text = _one(raw)
    assert row["status"] == "unknown_value" and row["action"] == "manual"
    assert row["edits"] == [] and checklist.inspect(raw)["first_preview"] == []
    assert "缺失值无法核对，另改 limit" in text and "不根据后续请求代填" in text


def test_duplicate_replies_count_once_but_do_not_assign_the_same_action():
    raw = example()
    request, error = raw["messages"][:2]
    second = deepcopy(request["tool_calls"][0])
    second["id"] = "2"
    second["function"]["arguments"] = broken(replacement="")
    request["tool_calls"].append(second)
    other = {**error, "tool_call_id": "2", "content": error["content"].replace('"0"', '"2"')}
    raw["messages"].insert(1, other)
    raw["tool_calls"].append({**deepcopy(raw["tool_calls"][0]), "tool_call_id": "2"})
    view = checklist.inspect(raw)
    assert view["reply_links"] == [{"call": 2, "turn": 2, "visible_from": 3, "for_calls": [1, 3]}]
    assert view["first"] == [1, 3] and not view["first_preview"]
    assert [r["action"] for r in view["rows"]] == ["verify", "manual"]
    assert checklist.markdown(view).count("- #2 第") == 1


def test_unverified_reply_cannot_clear_a_syntax_problem():
    raw = example()
    raw["tool_calls"][1]["result"]["data"] = _PRIVATE
    row, text = _one(raw)
    assert row["status"] == "unseen" and row["action"] == "preview"
    assert "没有核实到后续目标证据" in text and "补双引号" in text


def test_unsupported_repair_is_manual_and_carries_no_preview():
    row, text = _one(_raw([_table()]))
    assert row["action"] == "manual" and not row["edits"]
    assert "检查列定义中的数组下标" in text
