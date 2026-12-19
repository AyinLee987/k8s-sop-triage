"""Attach a later Deployment page only after its own reply was received."""

from argparse import Namespace

import pytest
from test_drift_first_followup import _read
from test_table_container_evidence import _BASE, _ONE, _query
from test_table_container_retry import _failed
from test_tool_localization_query import _raw

from scripts import decision_drift as cli


def test_failed_projection_precedes_the_later_snapshot(monkeypatch, capsys):
    h = _raw([_failed()], [_query(rows=[_BASE, dict(_BASE, name="private-another", containers=[_ONE])])])[
        "messages"
    ]
    links, _ = _read(h, monkeypatch, capsys, 1)
    assert links == []
    [before], text = _read(h, monkeypatch, capsys, 2)
    assert "container_pages" not in before
    assert "尚未核实" in text and "第 3 列" in text and "Deployment" not in text
    [after], text = _read(h, monkeypatch, capsys, 3)
    [page] = after["container_pages"]
    assert (page["prior_issued"], page["issued"], page["visible_from"]) == (1, 2, 3)
    assert page["objects"] == 2 and page["second_visible"] == page["no_second"] == 1
    assert "尚未核实" not in text and "不能指认" in text and "第 3 轮看到 #2" in text


@pytest.mark.parametrize("mutation", ["omitted", "count", "boolean", "duplicate", "source", "delay"])
def test_archive_and_replay_check_the_source_and_all_visible_counts(monkeypatch, mutation):
    h = _raw([_failed()], [_query()])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("example", h)])
    report = cli.collect(Namespace(followup=True, verify=True, stdin=False))
    [row] = report["records"]
    row["archive_by_issued"] = [2, 1]
    view = cli._compact_verified(report, followup=True)
    [linked] = view["records"][0]["followups"]
    assert linked["archive"] == 2 and linked["container_pages"][0]["archive"] == 1
    assert "#2（归档 #1）" in cli._render_verified(view, report)
    pages = row["container_pages"]
    if mutation == "omitted":
        pages.clear()
    elif mutation == "duplicate":
        pages.extend(pages[:])
    elif mutation == "count":
        pages[0]["no_second"] = 1
    elif mutation == "boolean":
        pages[0]["objects"] = True
    elif mutation == "source":
        pages[0]["prior_issued"] = 2
    else:
        pages[0]["visible_from"] += 1
    with pytest.raises(ValueError):
        cli._check_steps(h, row, followup=True)
