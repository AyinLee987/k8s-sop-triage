"""A decision to print a claim is distinct from the earlier ability to check it."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_catalog_answer import PREMISE, draft, live, route
from test_decision_drift_observer import _choose, _inspect, _model, _session
from test_diagnosis_draft import answer, broken, example
from test_drift_stream_replay import _OFFLINE, _steps

from scripts import decision_drift as cli
from scripts import drift_stream_replay
from triage import decision_drift as drift
from triage import decision_terminal


def _result(messages):
    before = deepcopy(messages)
    record = drift.locate(messages, compacted=False)
    assert record and messages == before
    cli._check_steps(messages, record)
    assert not record["events"] and not record["first"]
    return record.get("terminal")


def _answer(text):
    return {"role": "assistant", "content": text, "token_count": 92}


def test_no_backdating_an_inference_to_the_arrival_of_the_logs():
    history = live()
    proof = _result([*history, draft()])
    assert proof["turn"] == 4 and proof["source_visible"] == 3
    assert proof["issued"] is None and proof["prior"] == [1, 2]
    assert proof["kind"] == "check_recommendation_caller"
    assert "若" in decision_terminal.describe(proof)
    assert not _result(history[:-1])
    assert not _result([*history, draft(None)])
    history[1]["content"] = history[1]["content"].replace("v0.10.3", "v1.2.3")
    assert not _result([*history, draft()])


def test_report_is_conditional_on_actual_text_and_source(monkeypatch):
    history = live()
    issue = _result([*history, route()])
    assert issue["kind"] == "check_recommendation_product_route"
    assert issue["prior"] == [1, 2, 3] and issue["check"]["line"] == 2
    for replacement in ("原文：" + PREMISE, "撤回：" + PREMISE, "无法确认"):
        assert not _result([*history, draft(None, body=replacement)])
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [(None, [*history, route()])])
    result = cli.collect(Namespace(stdin=False, verify=True))
    assert result["summary"]["terminal"] == {issue["kind"]: 1}
    text = cli.render(result)
    assert "第 4 轮提交" in text and "时间相容" in text and PREMISE not in text


def test_status_is_local_to_the_terminal_block_only():
    ok = answer(json.dumps(example()))
    failed = answer(broken())
    assert not _result([_answer(ok)])
    assert not _result([_answer("no structured decision")])
    assert not _result([_answer("example\n~~~txt\nunfinished unrelated fence")])
    assert _result([_answer(ok + "\n尾注")])["kind"] == "text_after_report"
    both = _result([_answer(ok + "\n" + failed)])
    assert both["kind"] == "unreadable_report" and not both["locations"]
    note = _result([_answer(failed)])
    assert note["locations"] and note["ambiguous_pairs"]
    assert "分项边界" in decision_terminal.describe(note)
    assert "外文引号" not in str(note)


def test_count_recheck_is_local_to_a_written_claim_and_keeps_the_first_action_unchanged(monkeypatch):
    from test_decision_shipper import _answer as report
    from test_decision_shipper import _history, _page, _row

    h = _history(_page(_row(1)), _page(_row(1), _row(2)), batch=2)
    assert not _result(h[:1])
    assert not _result([*h, report("日志显示 2 次 collector busy")])
    messages = [*h, report()]
    issue = _result(messages)
    assert issue["kind"] == "check_shipper_count"
    assert issue["issued"] is None and issue["prior"] == [1, 2]
    assert issue["turn"] == issue["source_visible"] == 2
    assert issue["check"]["page"]["issued"] == 2
    assert drift.pending(messages, compacted=False)["terminal"] == issue
    assert drift.pending(messages, compacted=True) is None
    assert not drift.locate(messages, compacted=False)["first_issue"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [(None, messages)])
    result = cli.collect(Namespace(stdin=False, verify=True))
    assert result["summary"]["terminal"] == {"check_shipper_count": 1}
    result["records"][0]["archive_by_issued"] = [2, 1]
    text = cli.render(result)
    assert "第 2 轮提交" in text and "not_causes.0.why 写了 1 次" in text
    assert "#2（归档 #1） 中，第 1、2 行有 2 个不同告警批次" in text
    assert "#1（归档 #2） 有 1 条与该页完全重复" in text
    assert "新增批次" in text and "private" not in text


def test_later_overlap_does_not_change_the_time_of_the_independent_count():
    from test_decision_shipper import _answer as report
    from test_decision_shipper import _history, _page, _row

    h = _history(_page(_row(1), _row(2)), _page(_row(1)))
    assert not _result(h[:-1])
    issue = _result([*h, report()])
    assert issue["turn"] == 3 and issue["source_visible"] == 2
    text = decision_terminal.describe(issue)
    assert "第 2 轮可见的 #1" in text and "第 3 轮可见的 #2" in text
    with pytest.raises(ValueError):
        decision_terminal.review(h, report(), 2)


def test_terminal_question_never_replaces_an_earlier_tool_contradiction():
    actor, rows = _session()
    initial = actor.first
    final = {"role": "assistant", "content": answer(broken())}
    model = _model(final)
    _inspect(actor, model)
    _choose(actor, rows[:-1], model)
    observed = actor.current["terminal"]
    offline = drift.locate([*rows[:-1], final], compacted=False)
    assert observed == offline["terminal"] and observed["turn"] == 2
    assert actor.first == offline["first"] == initial


def test_stream_verifier_rejects_early_missing_or_changed_questions():
    issue = {"kind": "unreadable_report", "turn": 3}
    offline = dict(_OFFLINE, terminal=issue)
    steps = _steps()
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, offline)
    steps[-1][0]["terminal"] = issue
    assert drift_stream_replay.check(steps, offline)["terminal_checks"] == 1
    steps[0][0]["terminal"] = issue
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, offline)
