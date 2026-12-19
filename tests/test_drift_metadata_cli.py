"""End-to-end metadata warnings, separate from syntax and tool diagnostics."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_log_time import _time
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_drift_columns import _run
from test_drift_metadata import _REV, _SVC
from test_drift_selectors import _bad, _collect
from test_table_columns import _NAME, _PORT, _SERVICE_ERROR, _table
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_error_scope, drift_followup
from scripts import drift_stream_replay as stream
from triage import decision_drift
from triage.decision_drift_observer import DriftObserver


def revision():
    return _table("replicasets", _NAME + ",REV:" + _REV, count=2)


def test_successful_table_can_be_the_only_check_before_dispatch(monkeypatch):
    h, full, row = _run(monkeypatch, [revision()])
    assert not row["errors"] and not row["first_issue"] and not row["events"]
    assert "column_scope" not in full and "selector_checks" not in row
    assert full["action_scope"]["actions"] == full["metadata_scope"]["additional_runs"] == 1
    (action,) = decision_drift.earliest(row)
    assert decision_drift.locally_checkable(action)
    assert action["kind"] == "metadata_path" and action["turn"] == action["issued"] == 1
    assert action["metadata"] == [{"column": 2, "map": "annotations"}]
    text = cli.render(full)
    assert "第 2 列的注解键" in text and "缺少运算符" not in text
    assert _REV not in json.dumps(row) + text and "_SENSITIVE" not in text
    idx = next(i for i, m in enumerate(h) if m["role"] == "assistant")
    actor = DriftObserver([], **_ARGS)
    draft = _model(h[idx])
    _inspect(actor, draft)
    _choose(actor, h[:idx], draft, tools=_tools())
    assert actor.first_action == [action] and not actor.first_issue
    assert "page" not in actor.current["metadata_checks"][0]
    assert decision_drift.locate(h[: idx + 1], compacted=False)["first_action"] == [action]
    h[idx + 1]["content"] = "unreadable"
    assert decision_drift.locate(h, compacted=False)["first_action"] == [action]


def test_selector_column_and_map_share_one_location_but_parallel_issues_remain(monkeypatch):
    item = _table("services", f"{_NAME},{_PORT},SVC:{_SVC}", error=_SERVICE_ERROR, field="null")
    h, full, row, steps = _collect(monkeypatch, [item, revision()])
    assert full["action_scope"]["actions"] == 2 and full["action_scope"]["turns"] == 1
    assert full["metadata_scope"]["tied_runs"] == 1
    assert full["column_scope"]["columns"] == 1
    first, second = row["first_action"]
    assert [first["issued"], second["issued"]] == [1, 2]
    assert first["selector"] == "literal_null" and first["problems"][0]["column"] == 2
    assert first["metadata"] == [{"column": 3, "map": "labels"}]
    text = cli.render(full)
    assert "第 3 列的标签键" in text and "第 2 列把字段路径" in text and "field_selector" in text
    wrong = deepcopy(row)
    wrong["metadata_checks"][0]["page"] = {"rows": 0}
    with pytest.raises(ValueError):
        stream.check(steps, wrong)
    with pytest.raises(ValueError):
        cli._check_steps(h, wrong)


def test_metadata_takes_precedence_without_moving_a_later_selector(monkeypatch):
    _, full, row, steps = _collect(monkeypatch, [revision()], [_time()], [_bad()])
    assert row["first_action"][0]["turn"] == 1 and row["first_with_time"][0]["turn"] == 2
    assert full["metadata_scope"]["earlier_runs"] == 1
    assert full["action_scope"]["earlier_runs"] == 0
    checks = stream.check(steps, row)
    assert checks["selector_earlier"] == 0 and checks["metadata_drafts"] == 1


def test_nonempty_origin_has_no_error_receipt_and_no_implied_recovery():
    raw = _raw([revision()])
    h, a = raw["messages"], raw["tool_calls"]
    report = drift_error_scope.summarize({"sample": drift_error_scope.audit(h, a)})
    assert report["action_scope"]["metadata_drafts"] == report["action_scope"]["table_drafts"] == 1
    assert report["action_scope"]["table_matched"] == 0
    assert not report["records"]["sample"]["errors"]
    (entry,) = drift_followup.audit(h, a)["rows"]
    assert entry["kind"] == "metadata_path" and entry["origin"] == "nonempty"
    assert not entry["peers"] and not entry["first_rows"]
