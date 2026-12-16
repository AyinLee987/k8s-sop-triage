"""Conflicting filters must not turn into a recommended retry after a local quote fix."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import _plain
from test_log_arguments import broken
from test_log_filter_guard import CONFLICT, EXCLUDE, INCLUDE
from test_tool_followup_log import example

from scripts import review_queue
from triage import (
    log_arguments,
    log_filter_guard,
    timeline_notes,
    tool_checklist,
    trajectory,
)


@pytest.mark.parametrize("field", ["filter", "exclude_filter", "start_time", "end_time"])
def test_checklist_note_and_timeline_all_defer_to_filter_verification(field):
    request = broken(CONFLICT, field)
    raw = example(first=request)
    before = deepcopy(raw)
    warning = log_filter_guard.inspect(request)
    note = log_filter_guard.describe(warning)
    trace = trajectory.review(raw)
    view = log_arguments.inspect(raw, trace)
    assert note in log_arguments.markdown(view)
    checks = tool_checklist.inspect(raw)
    assert checks["first"] == [1] and checks["first_preview"] == []
    (row,) = checks["rows"]
    assert row["action"] == "verify" and row["edits"] == [] and row["filter_warning"] == warning
    assert note in tool_checklist.markdown(checks)
    finding = {"code": "invalid_log_arguments", "calls": [1]}
    timeline_notes.extend(raw, trace, [finding])
    assert finding["suggestion"] == note
    public = json.dumps([view, checks, finding], ensure_ascii=False)
    assert not any(s in public for s in (INCLUDE, EXCLUDE))
    assert before == raw


@pytest.mark.parametrize("conflict", [True, False])
def test_queue_does_not_promote_a_pointless_retry_or_hide_independent_repairs(conflict):
    raw = _plain()
    params = CONFLICT if conflict else {**CONFLICT, "exclude_filter": "timeout"}
    raw["messages"][2]["tool_calls"][2]["function"]["arguments"] = broken(params)
    row = review_queue.freeze(raw)
    first, second, log = row["hints"]
    assert first["action"] == second["action"] == "preview"
    assert row["group"] == "tools" and log["confirmed"]
    if conflict:
        assert log["action"] == "verify" and log["filter_warning"]["source"] == "quoted"
        assert "每一行" in log["advice"] and "只给" not in log["advice"]
    else:
        assert log["action"] == "preview" and "filter_warning" not in log
    assert not any(s in json.dumps(row, ensure_ascii=False) for s in (INCLUDE, EXCLUDE))
