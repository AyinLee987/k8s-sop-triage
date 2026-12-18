"""Two fields of one dispatch are one action, two parallel requests are two."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_decision_selectors import _error
from test_table_columns import _PORT, _SERVICE_ERROR, _table
from test_table_literals import table
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as stream
from triage import decision_drift as drift


def _collect(monkeypatch, *batches):
    h = _raw(*batches)["messages"]
    h[3 : 3 + len(batches[0])] = reversed(h[3 : 3 + len(batches[0])])
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("fixture", h)])
    full = cli.collect(Namespace(verify=True, stdin=False))
    row = full["records"][0]
    steps = []
    for i, m in enumerate(h):
        if m["role"] != "assistant":
            continue
        earlier = drift.locate(h[: i + 1], compacted=False)
        item = drift.pending(h[: i + 1], compacted=False)
        item.update(
            seen_issue=earlier["first_issue"],
            seen_with_time=earlier.get("first_with_time", earlier["first_issue"]),
            seen_action=drift.earliest(earlier),
        )
        steps.append((item, earlier["first"]))
    assert stream.check(steps, row)["selector_runs"] == 1
    return h, full, row, steps


def _bad():
    return table(field="null", label="null", error=_error(label="null"))


def test_parallel_selectors_do_not_depend_on_receipt_or_change_time_baseline(monkeypatch):
    h, full, row, steps = _collect(monkeypatch, [_bad(), _bad()], [_time()])
    assert full["action_scope"] == {
        "actions": 3,
        "turns": 2,
        "selector_drafts": 2,
        "runs": 1,
        "matching_diagnostics": 2,
        "earlier_runs": 1,
        "additional_runs": 0,
    }
    assert row["first_with_time"][0]["turn"] == 2
    assert "column_scope" not in full
    assert [e["issued"] for e in row["first_action"]] == [1, 2]
    limited = cli.collect(Namespace(verify=True, stdin=False, through_turn=1))
    assert limited["records"][0]["first_action"] == row["first_action"]
    text = cli.render(limited)
    assert text.count("**首次**") == 2 and "第 2 轮" not in text and "已看到 0 次" in text
    assert cli.render(full).count("返回的报错指向 field_selector") == 2
    altered = deepcopy(row)
    altered["selector_checks"][-1]["visible_from"] = 1
    with pytest.raises(ValueError):
        cli._check_steps(h, altered)
    with pytest.raises(ValueError):
        stream.check(steps, altered)


@pytest.mark.parametrize("error", [_error(), _SERVICE_ERROR])
def test_two_static_problems_one_action_and_only_one_matching_diagnostic(monkeypatch, error):
    _, full, row, steps = _collect(monkeypatch, [_table("pods", _PORT, field="null", error=error)])
    assert full["column_scope"]["additional_runs"] == 1
    assert full["action_scope"]["additional_runs"] == 0
    assert full["action_scope"]["actions"] == 1
    assert len(row["first_action"]) == 1
    spot = row["first_action"][0]
    assert spot["problems"] == [{"column": 1, "reason": "wrapped_path"}]
    assert spot["selector"] == "literal_null"
    text = cli.render(full)
    assert "field_selector" in text and "第 1 列" in text
    assert text.count("**首次**") == text.count("返回的报错指向") == 1
    assert ("返回的报错指向 field_selector" in text) == (error == _error())
    steps[0][0]["seen_action"][0].pop("selector")
    with pytest.raises(ValueError):
        stream.check(steps, row)


def test_selector_only_and_column_only_are_compared_with_separate_baselines(monkeypatch):
    _, full, _, _ = _collect(monkeypatch, [_bad()])
    assert full["action_scope"]["additional_runs"] == 1
    assert "column_scope" not in full
    other = _table("services", _PORT, error=_SERVICE_ERROR)
    _, full, row, steps = _collect(monkeypatch, [_bad()], [_time()], [other])
    assert full["column_scope"]["earlier_runs"] == 0
    assert full["action_scope"]["earlier_runs"] == 1
    assert stream.check(steps, row)["column_earlier"] == 0
