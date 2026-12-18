"""Check the language, the archive labels and the exact point each note appears."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_ports import PARTIAL, _failure
from test_endpoint_retry import _record

from scripts import decision_drift as cli
from scripts import drift_stream_replay as replay
from triage import decision_drift


def _history():
    return _record([_failure(PARTIAL)], [_failure()])["messages"]


def test_position_and_uncertainty_including_prior_and_archive(monkeypatch):
    h = _history()
    saved = deepcopy(h)
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", h)])
    result = cli.collect(Namespace(verify=True, stdin=False))
    report = result["records"][0]
    assert result["issues"]["with_issue"] == 0
    assert h == saved
    lines = [line for line in cli.render(result).splitlines() if "端口核查" in line]
    assert len(lines) == 4
    assert "第 1 轮准备发出 #1" in lines[0]
    assert "第 2 轮看到 #1" in lines[1] and "无法确定具体位置" in lines[1]
    assert "端点列表、地址列表、端点内的端口列表" in lines[1]
    assert "#1 的空值报错位置未明，不能认定重犯" in lines[2]
    assert "第 3 轮看到 #2" in lines[3] and "只有端点内的端口遍历" in lines[3]
    assert not any(word in str(lines) for word in ("boutique", "Cannot iterate", "metadata", "items"))
    report["archive_by_issued"] = [2, 1]
    assert "#1（归档 #2） 的空值报错位置未明" in cli.render(result)
    assert h == saved


def test_shared_prior_location_does_not_claim_this_request_failed():
    h = _record([_failure(), _failure()], [_failure()])["messages"]
    result = decision_drift.locate(h, compacted=False)
    notice = cli._port_note(result["port_checks"][4])
    assert "#1、#2 已在同范围" in notice and "准备发出 #3" in notice


def _pair():
    h = _history()
    report = decision_drift.locate(h, compacted=False)
    steps = []
    for i, msg in enumerate(h):
        if msg["role"] == "assistant":
            step = decision_drift.pending(h[: i + 1], compacted=False)
            step["seen_issue"] = []
            steps.append((step, []))
    return steps, report


def test_stream_receipts_checked_on_next_decision():
    steps, report = _pair()
    counts = replay.check(steps, report)
    assert counts["port_draft"] == 2 and counts["port_located"] == counts["port_ambiguous"] == 1


@pytest.mark.parametrize("fault", ["early", "late", "lost", "prior", "first", "ghost", "stage", "extra"])
def test_stream_rejects_false_proof_or_wrong_time(fault):
    steps, report = _pair()
    rows = report["port_checks"]
    if fault == "early":
        rows[1]["visible_from"] = 1
    elif fault == "late":
        rows[-1]["visible_from"] = 4
    elif fault == "lost":
        rows.pop()
    elif fault == "prior":
        rows[2]["prior"] = [True]
    elif fault == "first":
        rows[0]["turn"] = True
    elif fault == "ghost":
        steps[0][0]["port_checks"].append(deepcopy(rows[-1]))
    elif fault == "stage":
        rows[0]["stage"] = "unknown"
    else:
        rows[0]["visible_from"] = 1
    with pytest.raises(ValueError):
        replay.check(steps, report)
    if fault != "ghost":
        with pytest.raises(ValueError):
            cli._check_steps(_history(), report)
