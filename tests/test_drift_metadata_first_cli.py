"""First same-kind attempts stay separate from the CLI's confirmed evidence pages."""

from argparse import Namespace

import pytest
from test_drift_first_followup import _read
from test_drift_metadata_rows import _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_first_followup as links


def _other():
    return _page([{"n": _ROW["n"]}], ".items[] | {n:.metadata.name}")


def test_first_unrelated_projection_does_not_count_as_a_success_or_peek_at_reply(monkeypatch, capsys):
    h = _raw([_origin()], [_other()], [_page([_ROW])])["messages"]
    [early], before = _read(h, monkeypatch, capsys, 2)
    [query] = early["metadata_queries"]
    assert "state" not in query and "visible_from" not in query
    assert "未输出 ReplicaSet 顶层发布序号" in before and "尚未看到回包" in before
    assert "返回了数据" not in before and "非空" not in before
    [seen], text = _read(h, monkeypatch, capsys, 3)
    assert seen["metadata_queries"] == [{**query, "state": "nonempty", "visible_from": 3}]
    assert "第 3 轮返回了数据" in text and "未核实后查" in text
    assert not links.has_followup(seen) and links.followup_usage([seen]) == (0, 0, {})
    [later], text = _read(h, monkeypatch, capsys)
    assert later["metadata_queries"] == seen["metadata_queries"]
    assert "第 4 轮看到 #3" in text and "#2" in text and "private" not in text
    assert links.has_followup(later) and links.followup_usage([later]) == (1, 1, {})


def test_two_concurrent_drafts_are_preserved_with_their_own_archive_positions(monkeypatch):
    h = _raw([_origin(pattern="private")], [_page([dict(_ROW, r=None)]), _other()])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("example", h)])
    report = cli.collect(Namespace(followup=True, verify=True, stdin=False))
    report["records"][0]["archive_by_issued"] = [2, 3, 1]
    view = cli._compact_verified(report, followup=True)
    [source] = view["records"][0]["followups"]
    assert [(q["issued"], q["archive"]) for q in source["metadata_queries"]] == [(2, 3), (3, 1)]
    text = cli._render_verified(view, report)
    assert "未见非空目标值" in text and "未输出" in text and "原表有整行筛选" in text
    assert "#2（归档 #3）" in text and "#3（归档 #1）" in text


@pytest.mark.parametrize("damage", ["omit", "extra", "source", "turn", "future", "target", "state"])
def test_each_visible_draft_and_receipt_is_rebuilt_independently(monkeypatch, damage):
    h = _raw([_origin()], [_other()], [_page([_ROW])])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("example", h)])
    record = cli.collect(Namespace(followup=True, verify=True, stdin=False))["records"][0]
    rows = record["metadata_queries"]
    if damage == "omit":
        rows.clear()
    elif damage == "extra":
        rows.append(dict(rows[0], turn=12))
    elif damage == "source":
        rows[0]["prior_issued"] = True
    elif damage == "turn":
        rows[0]["turn"] = 1
    elif damage == "future":
        rows[0]["visible_from"] = 4
    elif damage == "target":
        rows[0]["projection"]["target"] = "map"
    else:
        rows[0]["state"] = "empty"
    with pytest.raises(ValueError):
        cli._check_steps(h, record, followup=True)
