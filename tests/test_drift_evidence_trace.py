"""Opt-in dependency traces never shift a draft finding or expose tool bodies."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_scope import _card
from test_decision_scope import _page as card_page
from test_decision_series import EXACT, _pending, root
from test_decision_shipper import _answer, _history, _page, _row
from test_drift_answer_evidence import _rows
from test_log_end_time import _ERROR
from test_tool_followup_log import example

from scripts import decision_drift as cli


def _collect(monkeypatch, h, turn=None):
    before = deepcopy(h)
    data = {"messages": h, "compacted": False}
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [(None, data)])
    args = Namespace(stdin=True, verify=True, through_turn=turn)
    original = cli.collect(args)
    assert "evidence_trace" not in original["records"][0]
    args.trace_evidence = True
    traced = cli.collect(args)
    text = cli.render(traced)
    rows = traced["records"][0].pop("evidence_trace")
    assert original == traced and h == before
    for word in ("tool_call_id", "frontend-test-private", "Unknown string format", "private-row-marker"):
        assert word not in text and word not in json.dumps(rows)
    return rows, text


def _session(pod="frontend-test-private", batch=1):
    single = _page(_row(1))
    failure = ("error", ({**single[1][0], "pod_name": pod, "end_time": "null"}, _ERROR + ":\n\n"))
    return [*_history(failure, single, _page(_row(1), _row(2)), batch=batch), _answer()]


def test_a_later_witness_is_distinct_from_the_first_read_and_submission(monkeypatch):
    rows, text = _collect(monkeypatch, _session())
    (item,) = rows
    assert item["submitted"] == 4 and item["field"] == "not_causes.0.why"
    assert item["without_tools"] == item["without_cited"] == "absent" and item["only_cited"] == "same"
    assert [p["without"] for p in item["pages"]] == ["other_overlap", "absent"]
    assert item["time_context"] == [
        {"issued": 1, "turn": 1, "visible_from": 2, "first_rows": [2], "first_visible": 3, "linked": [3]}
    ]
    assert "首次看到后查有数据（#2）" in text and "本项复核引用 #3" in text


@pytest.mark.parametrize("turn", [1, 2, 3])
def test_no_preview_of_a_future_question_from_a_clipped_prefix(monkeypatch, turn):
    rows, text = _collect(monkeypatch, _session(), turn)
    assert not rows and "not_causes.0.why" not in text and "本项复核引用" not in text


def test_parallel_or_other_pod_is_not_linked_to_a_time_error(monkeypatch):
    for h in (_session("frontend-other"), _session(batch=3)):
        rows, _ = _collect(monkeypatch, h)
        assert not rows[0]["time_context"]
    rows, _ = _collect(monkeypatch, _session(batch=2))
    assert rows[0]["time_context"][0]["first_rows"] == [2, 3]


def test_a_replacement_page_and_a_submission_only_calculation(monkeypatch):
    page = card_page(*_card())
    rows, text = _collect(monkeypatch, _rows(True, page, page))
    assert rows[0]["pages"][0]["without"] == "new_source" and "来源改变" in text
    p = rows[0]["pages"][0]
    assert p["remaining_sources"] == [2] and p["replacement"] == [{"issued": 2, "turn": 2, "visible_from": 3}]
    assert p["without_both"] == "absent" and "第 3 轮的 #2" in text
    three, _ = _collect(monkeypatch, _rows(True, page, page, page))
    assert three[0]["pages"][0]["without_both"] == "new_source"
    h = example()["messages"][:-1] + [_pending(root(explains=EXACT))]
    rows, text = _collect(monkeypatch, h)
    assert not rows[0]["pages"] and rows[0]["without_tools"] == "same"
    assert "遮住全部工具回包正文，该项不变" in text
