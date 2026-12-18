"""The readable report must show the reply on the turn that first revealed it."""

from argparse import Namespace
from copy import deepcopy

from test_drift_ports import _history
from test_endpoint_dispatch import FIRST, SECOND, _bad
from test_endpoint_query import BAD_IP, query
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from triage.tool_review_card import _CODES


def _report(monkeypatch, h, turn, mapping=None):
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("case", h)])
    report = cli.collect(Namespace(stdin=False, verify=True, through_turn=turn))
    if mapping:
        report["records"][0]["archive_by_issued"] = mapping
    saved = deepcopy(report)
    text = cli.render(report)
    assert report == saved
    assert not any(s in text for s in (".items", "Cannot index", "boutique", "tool_call_id"))
    return text


def test_nonfirst_error_time_and_reference_are_visible_only_when_known(monkeypatch):
    unrelated = _bad(FIRST.replace("|", '|select(.metadata.name=="other")|', 1))
    h = _raw([unrelated], [_bad()], [query(SECOND, err=BAD_IP)])["messages"]
    early = _report(monkeypatch, h, 2)
    assert "看到 #1 报错" in early and "看到 #2 报错" not in early
    txt = _report(monkeypatch, h, 3)
    assert "第 3 轮看到 #2 报错" in txt and "第 2 轮发出" in txt
    assert "#2 的报错在第 3 轮已可见" in txt
    assert "看到 #3 报错" not in txt
    end = _report(monkeypatch, h, None, [2, 3, 1])
    assert "第 4 轮看到 #3（归档 #1） 报错" in end
    assert "#2（归档 #3） 的报错在第 3 轮已可见" in end


def test_parallel_unresolved_reports_retain_all_prior_errors(monkeypatch):
    h = _raw([_bad(), _bad()], [query(SECOND)])["messages"]
    text = _report(monkeypatch, h, 2)
    assert "#1、#2 的报错在第 2 轮已可见" in text
    assert text.count("第 2 轮看到") == 2


def test_port_notices_are_not_doubled_and_labels_are_closed(monkeypatch):
    text = _report(monkeypatch, _history(), 3)
    assert text.count("第 2 轮看到 #1") == 1
    assert text.count("第 3 轮看到 #2") == 1
    assert set(cli._ERROR_NAMES) == set().union(*_CODES.values())
