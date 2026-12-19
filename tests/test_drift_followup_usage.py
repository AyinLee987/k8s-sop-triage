"""Headline and shared followup counts use issued positions, scoped to one investigation."""

from copy import deepcopy

from test_drift_endpoint_changes import _NUMBER, _VALUES, CORRECT, _bad
from test_drift_first_followup import _read
from test_endpoint_query import query
from test_table_container_evidence import _query
from test_table_container_retry import _failed
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_first_followup as links
from scripts import drift_prefix_containers


def _report(*histories):
    rows = []
    for i, h in enumerate(histories):
        r = cli.decision_drift.locate(h, compacted=False)
        r["container_pages"] = drift_prefix_containers.trace(h, r["container_checks"])
        rows.append(dict(r, run="case" + str(i), archive_by_issued=list(range(r["calls"], 0, -1))))
    return {"records": rows, "checked_prefixes": True}


def test_change_and_receipt_are_one_request_but_only_later_a_verified_page(monkeypatch, capsys):
    h = _raw([_bad(_NUMBER)], [query(CORRECT, _VALUES)])["messages"]
    _, draft = _read(h, monkeypatch, capsys, 2)
    _, reply = _read(h, monkeypatch, capsys, 3)
    assert "后续请求共 1 次，其中 0 次" in draft
    assert "后续请求共 1 次，其中 1 次" in reply


def test_shared_within_one_run_but_never_across_runs():
    h = _raw([_failed(), _failed()], [_query()])["messages"]
    report = _report(h, h)
    before = deepcopy(report)
    compact = cli._compact_verified(report, followup=True)
    text = cli._render_verified(compact, report)
    assert before == report
    assert "4 次工具调用中，4 次能核对" in text
    assert "后续请求共 2 次，其中 2 次" in text
    assert text.count("后续 #3（归档 #1） 同时关联 #1（归档 #3）、#2") == 2


def test_two_different_snapshots_for_one_source_remain_two_requests():
    r = _report(_raw([_failed()], [_query()], [_query()])["messages"])
    compact = cli._compact_verified(r, followup=True)
    text = cli._render_verified(compact, r)
    assert "1 次工具调用中，1 次能核对" in text
    assert "后续请求共 2 次，其中 2 次" in text and "同时关联" not in text


def test_filter_changes_cannot_borrow_a_page_or_duplicate_an_existing_link():
    rows = [
        {"issued": 1, "filter_check": {"later": [{"issued": 3}, {"issued": 4, "page": {"visible_from": 5}}]}},
        {"issued": 2, "log_pages": [{"issued": 4}], "single_page": {"issued": [4]}},
    ]
    assert links.followup_usage(rows) == (2, 1, {4: [1, 2]})
    assert links.followup_usage([{"issued": 1, "filter_check": {"later": []}}]) == (0, 0, {})
