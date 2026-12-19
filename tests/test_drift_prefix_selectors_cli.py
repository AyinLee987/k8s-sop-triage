"""The default, prefix and archive views must agree on the original two sources."""

from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_selectors import _error
from test_drift_first_followup import _read
from test_drift_prefix_selectors import _DEPLOY, _bad
from test_table_literals import _ALL, _FIELD, _PATTERN, table
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_first_followup


def _history():
    second = table(field="null", pattern="null", kind="deployments", error=_error(resource=_DEPLOY))
    h = _raw(
        [_bad(label="null"), second],
        [table("private-null"), table("private-null", kind="deployments", expr=".spec.replicas")],
    )["messages"]
    h[3:5] = reversed(h[3:5])
    h[6:8] = reversed(h[6:8])
    return h


def test_retries_can_be_seen_before_their_results_are_available(monkeypatch, capsys):
    h = _history()
    for turn in (1, 2):
        links, text = _read(h, monkeypatch, capsys, turn)
        assert [l["issued"] for l in links] == [1, 2]
        assert not any("selector_pages" in l for l in links)
        assert text.count("尚未核实") == 2 and "清空了" not in text
        assert "2 次工具调用中，0 次能核对" in text
    (first, second), text = _read(h, monkeypatch, capsys, 3)
    [a], [b] = first["selector_pages"], second["selector_pages"]
    assert a["issued"] == 3 and a["cleared"] == _ALL and a["matching_rows"] == 1
    assert b["issued"] == 4 and b["cleared"] == [_FIELD, _PATTERN] and b["matching_rows"] is None
    assert "尚未核实" not in text and "1 行含小写 null" in text
    assert text.count("扩大对象范围") == 1 and text.count("无法按原列对照") == 1
    assert "2 次工具调用中，2 次能核对" in text


def test_followup_tally_counts_sources_with_changes_or_evidence_only(monkeypatch, capsys):
    assert not drift_first_followup.has_followup({"archive": 3, "filter_check": {"later": []}})
    assert drift_first_followup.has_followup({"filter_check": {"later": [{"issued": 4}]}})
    h = _raw([_bad()], [table("private")], [table("private")])["messages"]
    [source], text = _read(h, monkeypatch, capsys)
    assert len(source["selector_pages"]) == 2
    assert "1 次工具调用中，1 次能核对" in text


def _collect(h, monkeypatch):
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", h)])
    return cli.collect(Namespace(followup=True, verify=True, stdin=False))


def test_both_batches_change_archive_order_without_moving_the_logical_sources(monkeypatch):
    report = _collect(_history(), monkeypatch)
    [record] = report["records"]
    record["archive_by_issued"] = [2, 1, 4, 3]
    before = deepcopy(report)
    view = cli._compact_verified(report, followup=True)
    [left, right] = view["records"][0]["followups"]
    assert (left["archive"], right["archive"]) == (2, 1)
    assert (left["selector_pages"][0]["archive"], right["selector_pages"][0]["archive"]) == (4, 3)
    text = cli._render_verified(view, report)
    assert "#3（归档 #4）" in text and "#4（归档 #3）" in text
    assert before == report


@pytest.mark.parametrize(
    "variant",
    ["count", "order", "source", "visible", "duplicate", "omission", "condition", "columns", "matched"],
)
def test_verifier_recomputes_each_selector_comparison(monkeypatch, variant):
    h = _history()
    [record] = _collect(h, monkeypatch)["records"]
    rows = record["selector_pages"]
    if variant == "count":
        rows[0]["count"] = True
    elif variant == "order":
        rows.reverse()
    elif variant == "source":
        rows[1]["prior_issued"] = 1
    elif variant == "visible":
        rows[0]["visible_from"] -= 1
    elif variant == "duplicate":
        rows.append(rows[0])
    elif variant == "omission":
        rows.pop()
    elif variant == "condition":
        rows[0]["cleared"].remove("label_selector")
    elif variant == "columns":
        rows[1]["same_columns"] = True
    else:
        rows[1]["matching_rows"] = 0
    with pytest.raises(ValueError):
        cli._check_steps(h, record, followup=True)
