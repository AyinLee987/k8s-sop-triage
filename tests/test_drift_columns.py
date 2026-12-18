"""Keep syntactic column defects distinct from later errors and legacy issue series."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_log_time import _time
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_table_columns import (
    _APP,
    _LABEL,
    _LABEL_ERROR,
    _NAME,
    _PORT,
    _SERVICE_ERROR,
    _table,
)
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as stream
from triage import decision_drift
from triage.decision_drift_observer import DriftObserver


def _bad():
    return _table("services", f"{_PORT},{_APP}", error=_SERVICE_ERROR)


def _run(monkeypatch, *batches):
    h = _raw(*batches)["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", h)])
    before = deepcopy(h)
    full = cli.collect(Namespace(stdin=False, verify=True))
    assert h == before
    return h, full, full["records"][0]


def test_only_the_label_case_calls_for_checking_tool_choice(monkeypatch):
    label = _table("endpointslices", f"{_NAME},{_LABEL}", error=_LABEL_ERROR)
    _, full, row = _run(monkeypatch, [label, _bad()])
    assert [a["issued"] for a in row["first_action"]] == [1, 2]
    text = cli.render(full)
    assert text.count("kubernetes_jq_query") == 1
    assert "第 2 列把双引号" in text and "原查询范围和整行筛选" in text
    assert "核对路径写法，保留所需列" in text and "转义" not in text


def test_columns_are_checked_on_the_draft_not_the_following_reply(monkeypatch):
    _, full, r = _run(monkeypatch, [_bad()])
    assert not r["first_issue"] and not r["first"] and "first_with_time" not in r
    assert r["first_action"][0]["turn"] == 1 and len(r["first_action"]) == 1
    assert full["column_scope"] == {
        "drafts": 1,
        "columns": 2,
        "matching_diagnostics": 1,
        "additional_runs": 1,
        "earlier_runs": 0,
        "tied_runs": 0,
        "with_issue_including_columns": 1,
    }
    text = cli.render(full)
    assert "未定位到" not in text and "0 份能定位" not in text and "第 1 轮 发出 #1" in text
    assert "第 2 轮看到 #1 返回的报错指向第 1 列" in text and "第 2 列把字段" in text
    assert "SYNTH" not in text and "端口号" not in text
    first = cli.collect(Namespace(stdin=False, verify=True, through_turn=1))
    assert first["records"][0]["first_action"] == r["first_action"]
    assert first["column_scope"]["matching_diagnostics"] == 0
    assert "第 2 轮" not in cli.render(first)


@pytest.mark.parametrize("order", ["first", "tied", "later"])
def test_time_series_is_preserved_including_parallel_ties(monkeypatch, order):
    batches = {
        "first": [[_bad()], [_time()]],
        "tied": [[_bad(), _time(), _bad()]],
        "later": [[_time()], [_bad()]],
    }
    h, full, r = _run(monkeypatch, *batches[order])
    assert r["first_with_time"][0]["turn"] == (2 if order == "first" else 1)
    assert full["column_scope"]["earlier_runs"] == int(order == "first")
    assert full["column_scope"]["tied_runs"] == int(order == "tied")
    assert not full["column_scope"]["additional_runs"]
    expected = [1, 2, 3] if order == "tied" else [1]
    assert [x["issued"] for x in r["first_action"]] == expected
    assert cli.render(full).count("**首次**") == len(expected)
    steps = []
    for i, m in enumerate(h):
        if m["role"] != "assistant":
            continue
        step = decision_drift.pending(h[: i + 1], compacted=False)
        local = decision_drift.locate(h[: i + 1], compacted=False)
        step.update(
            seen_issue=local["first_issue"],
            seen_with_time=local.get("first_with_time", local["first_issue"]),
            seen_action=decision_drift.earliest(local),
        )
        steps.append((step, local["first"]))
    assert stream.check(steps, r)["column_draft"] == (2 if order == "tied" else 1)
    wrong = deepcopy(r)
    wrong["column_checks"][-1]["visible_from"] = 1
    with pytest.raises(ValueError):
        stream.check(steps, wrong)
    with pytest.raises(ValueError):
        cli._check_steps(h, wrong)
    steps[0][0]["seen_action"] = []
    with pytest.raises(ValueError):
        stream.check(steps, r)


def test_observer_exposes_positions_without_mutating_the_chosen_request():
    rows = _raw([_bad()])["messages"]
    actor = DriftObserver(rows[:2], **_ARGS)
    assert actor.first_action == []
    model = _model(rows[2])
    _inspect(actor, model)
    _choose(actor, rows[:2], model, tools=_tools())
    expected = decision_drift.locate(rows[:3], compacted=False)["first_action"]
    assert actor.first_action == expected and actor.first_with_time == []
    actor.first_action[0]["problems"].clear()
    assert actor.first_action == expected
    actor.current["column_checks"].clear()
    assert actor.first_action == expected
