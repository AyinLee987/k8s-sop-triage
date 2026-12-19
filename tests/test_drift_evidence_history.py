"""Same public submission rechecked with each full batch, never an earlier assistant draft."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_series import EXACT, _pending, root
from test_decision_shipper import _answer, _history, _page, _row
from test_drift_example import _demo
from test_tool_followup_log import example

from scripts import decision_drift as cli
from scripts import drift_evidence_history as timeline


def _read(monkeypatch, messages, *, turn=None):
    before = deepcopy(messages)
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("test", messages)])
    args = Namespace(stdin=False, verify=True, through_turn=turn, trace_evidence=True)
    original = cli.collect(args)
    args.evidence_history = True
    updated = cli.collect(args)
    text = cli.render(updated)
    rows = updated["records"][0].pop("evidence_history")
    assert original == updated and messages == before
    for token in ("private", "tool_call_id", "took_ms", "2025-", "frontend-test"):
        assert token not in text + json.dumps(rows)
    return rows, text


def _log(*pages, batch=1):
    return [*_history(*pages, batch=batch), _answer()]


def test_missed_by_terminal_only_scan_with_actual_competing_pages(monkeypatch):
    first = _page(_row(1), _row(2))
    other = _page(_row(2), _row(3))
    h = _log(first, other)
    assert not cli.decision_drift.locate(h, compacted=False).get("terminal")
    [story], text = _read(monkeypatch, h)
    assert story["submitted"] == 3 and not story["at_submission"]
    a, b = story["changes"]
    assert (a["turn"], a["change"], a["sources"]) == (2, "appeared", [1])
    assert (b["turn"], b["change"], b["sources"]) == (3, "lost", [])
    assert a["without_batch"] == b["without_batch"] == "previous"
    assert b["control"] is None and b["singles"] == [{"issued": 2, "without": "previous"}]
    assert "交卷时已无此提示" in text
    assert _read(monkeypatch, _log(first, other, batch=2))[0] == []


def test_latest_batch_and_control_pages_are_disjoint(monkeypatch):
    noop = _page(_row(4))
    first = _page(_row(1), _row(2))
    other = _page(_row(1), _row(3))
    h = _log(noop, noop, first, noop, other, batch=2)
    [story], text = _read(monkeypatch, h)
    a, b = story["changes"]
    assert a["sources"] == [3] and a["overlaps"] == []
    assert b["batch"] == [4, 5] and b["without_batch"] == "previous"
    assert b["control"] == {"issued": [1, 2], "without": "current"}
    assert [p["without"] for p in b["singles"]] == ["current", "previous"]
    assert "任一页" in text and "#5" in text
    h[-3:-1] = reversed(h[-3:-1])
    assert _read(monkeypatch, h) == ([story], text)


def test_repeated_submission_clock_does_not_create_transitions(monkeypatch):
    h = example()["messages"][:-1] + [_pending(root(explains=EXACT))]
    [story], text = _read(monkeypatch, h)
    assert story["at_submission"] and story["changes"] == [
        {"turn": 1, "change": "appeared", "sources": [], "overlaps": []}
    ]
    assert "未读工具回包时" in text


def test_later_overlap_is_distinct_from_a_change_in_main_source(monkeypatch):
    h = _log(_page(_row(1), _row(2)), _page(_row(1)), _page(_row(3)))
    [story], text = _read(monkeypatch, h)
    assert [(p["change"], p["sources"], p["overlaps"]) for p in story["changes"]] == [
        ("appeared", [1], []),
        ("overlap", [1], [2]),
    ]
    assert story["at_submission"] and "重叠说明改变" in text
    assert timeline._change(([1], [2]), ([2], [1]), True) == "source"
    assert timeline._change(None, ([1], []), True) == "restored"


def test_no_future_answer_in_truncated_input_and_no_side_files(tmp_path):
    data = {"compacted": False, "messages": _log(_page(_row(1), _row(2)), _page(_row(1)))}
    for end in (1, 2):
        raw = json.loads(
            _demo(tmp_path, "--through-turn", str(end), "--evidence-history", "--json", data=data)
        )
        assert raw["records"][0]["evidence_history"] == []
    text = _demo(tmp_path, "--evidence-history", data=data)
    assert "终稿回看" in text and "第 3 轮提交" in text and "第 2 轮首次能提示" in text


@pytest.mark.parametrize("option", ["--first-verified", "--after-replies"])
def test_no_silently_dropped_request_for_timeline(option, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--stdin", "--evidence-history", option])
    captured = capsys.readouterr()
    assert stop.value.code == 2 and "--evidence-history requires" in captured.err and not captured.out
