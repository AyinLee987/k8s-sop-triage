"""Re-reading the same log excerpt must not suppress or inflate one single-page check."""

import json
from copy import deepcopy

import pytest
from test_decision_shipper import _answer, _history, _page, _row, _see
from test_log_funnel import STAMP

from scripts import drift_evidence_history, drift_evidence_trace
from triage import decision_drift, decision_terminal


def _busy():
    return _page(_row(1), _row(3))


def _flush(n=2, size=200):
    return _row(n, severity="info", message="batch flushed", bytes=200 * size)


def _later(page):
    status, (args, body) = page
    before = f"Query executed at: {STAMP}"
    assert before in body
    return status, (args, body.replace(before, "Query executed at: 2026-01-01T00:00:05Z"))


@pytest.mark.parametrize("copies,batch", [(1, 1), (2, 1), (2, 2), (3, 1), (3, 2), (3, 3)])
@pytest.mark.parametrize("reverse", [False, True])
def test_repeated_visible_page_is_neither_more_events_nor_a_reason_to_drop_the_warning(
    copies, batch, reverse
):
    page = _busy()
    h = _history(page, *[_later(page) for _ in range(copies - 1)], batch=batch)
    if reverse:
        h[-batch:] = reversed(h[-batch:])
    check = _see(h)
    assert check and check["page"]["issued"] == 1 and check["page"]["lines"] == [1, 2]
    assert [p["issued"] for p in check["overlaps"]] == list(range(2, copies + 1))
    assert all(p["same_rows"] == 2 for p in check["overlaps"])
    text = decision_terminal.describe(decision_terminal.review(h, _answer(), copies - batch + 2))
    assert "2 个不同告警批次" in text and ("不能累加" in text) == (copies > 1)


def _total_changed(matched=None):
    status, (args, body) = _busy() if matched is None else _page(_row(1), _row(3), include="collector")
    data = body.replace("Total logs found before filtering: 2", "Total logs found before filtering: 3")
    if matched:
        data = data.replace("Matched: 2 logs (100.0%", f"Matched: {matched} logs ({matched / 3 * 100:.1f}%")
    return status, (args, data.replace("Showing all 2 logs", "Showing all 2 filtered logs"))


@pytest.mark.parametrize(
    "one,two",
    [
        (_busy(), _page(_row(1), _row(3, took_ms=813))),
        (_busy(), _page(_row(1), _row(2))),
        (_busy(), _page(_row(1), _row(3), pod="frontend-other")),
        (_busy(), _page(_row(1), _row(3), include="collector")),
        (_busy(), _page(_row(1), _row(3), _flush(4))),
        (_page(_row(1), _flush(), _row(3)), _page(_row(1), _flush(size=201), _row(3))),
        (_busy(), _total_changed()),
        (_total_changed(2), _total_changed(3)),
    ],
)
def test_equal_warning_counts_are_not_enough_for_a_common_page(one, two):
    assert _see(_history(one)) and _see(_history(two))
    assert not _see(_history(one, two))
    assert not _see(_history(two, one, one, batch=2))


@pytest.mark.parametrize("copies", [2, 3])
def test_masking_the_primary_promotes_a_previously_overlapping_copy(copies):
    h = [*_history(*[_busy() for _ in range(copies)]), _answer()]
    original = deepcopy(h)
    report = decision_drift.locate(h, compacted=False)
    [item] = drift_evidence_trace.trace(h, report)
    assert h == original and item["without_cited"] == "absent"
    primary, *others = item["pages"]
    assert primary["without"] == "new_source"
    assert primary["replacement"] == [{"issued": 2, "turn": 2, "visible_from": 3}]
    assert primary["without_both"] == ("absent" if copies == 2 else "new_source")
    assert all(r["overlap"] and r["without"] == "other_overlap" for r in others)
    [story] = drift_evidence_history.trace(h, report)
    assert story["at_submission"]
    assert [step["change"] for step in story["changes"]] == ["appeared"] + ["overlap"] * (copies - 1)
    assert "private" not in json.dumps([story, item])
