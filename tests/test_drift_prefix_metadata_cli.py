"""The CLI retains only page counts available at the current decision."""

import json
from argparse import Namespace
from pathlib import Path

import pytest
from test_drift_first_followup import _read
from test_drift_metadata_followup import _DIRECT as LABEL
from test_drift_metadata_followup import _first, query
from test_drift_metadata_rows import _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import decision_drift as cli


def test_public_example_tells_when_the_new_value_became_visible(monkeypatch, capsys):
    path = Path(__file__).resolve().parents[1] / "examples/drift-metadata.json"
    h = json.loads(path.read_bytes())["messages"]
    [draft], text = _read(h, monkeypatch, capsys, 2)
    assert "metadata_pages" not in draft
    [later], text = _read(h, monkeypatch, capsys, 3)
    [page] = later["metadata_pages"]
    assert page["projection"]["rows"] == 2 and page["projection"]["nonblank"] == 1
    assert "第 3 轮看到 #2 的 jq 回包" in text
    assert "2 行中有 1 行读到切片服务标签，带对象名" in text
    assert "internal" not in text and "未核实与原表逐行对应" in text


def test_link_is_only_visible_after_the_new_tool_replies(monkeypatch, capsys):
    h = _raw([_origin()], [_page([_ROW])])["messages"]
    [before], text = _read(h, monkeypatch, capsys, 2)
    assert "metadata_pages" not in before and "未核实后查" in text and "同名且" not in text
    assert _read(h[:-2] + [None], monkeypatch, capsys, 2) == ([before], text)
    [later], text = _read(h, monkeypatch, capsys)
    [page] = later["metadata_pages"]
    assert page["issued"] == 2 and page["visible_from"] == 3
    assert "第 3 轮看到 #2 的 jq 回包" in text and "原表 2 行中，1 行同名且创建时间相同" in text
    assert "未核对 UID" in text and "未核实后查" not in text
    assert "7654321" not in text


def test_raw_values_without_names_or_a_join_are_separate_pages(monkeypatch, capsys):
    expr = LABEL.replace("name: .metadata.name, ", "")

    def page():
        return query(expr, [{"value": "private-label"}])

    h = _raw([_first(pattern="private-a")], [page()], [page()])["messages"]
    [later], text = _read(h, monkeypatch, capsys)
    assert [p["issued"] for p in later["metadata_pages"]] == [2, 3]
    assert text.count("1 行读到切片服务标签，不带对象名") == 2
    assert text.count("原表有整行筛选") == 2 and text.count("未核实与原表逐行对应") == 2
    assert "2 行读到" not in text


def test_tied_sources_archive_slots_and_stale_future_pages(monkeypatch):
    h = _raw([_origin(), _origin()], [_page([_ROW])])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("example", h)])
    report = cli.collect(Namespace(followup=True, verify=True, stdin=False))
    record = report["records"][0]
    record["archive_by_issued"] = [3, 1, 2]
    view = cli._compact_verified(report, followup=True)
    a, b = view["records"][0]["followups"]
    assert [a["archive"], b["archive"]] == [3, 1]
    for source in (a, b):
        [item] = source["metadata_pages"]
        assert item["issued"] == 3 and item["archive"] == 2 and item["prior_issued"] == source["issued"]
    text = cli._render_verified(view, report)
    assert text.count("#3（归档 #2） 的 jq 回包") == 2
    assert text.count("后续 #3（归档 #2） 同时关联 #1（归档 #3）、#2（归档 #1）") == 1
    assert "后续请求共 1 次，其中 1 次" in text
    record["metadata_pages"][0]["visible_from"] = 4
    with pytest.raises(ValueError):
        cli._check_steps(h, record, followup=True)


@pytest.mark.parametrize("mutation", ["count", "before", "duplicate", "omit", "swapped"])
def test_verify_recalculates_the_visible_slice(monkeypatch, mutation):
    h = _raw([_origin()], [_page([_ROW])], [_page([_ROW])])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("example", h)])
    record = cli.collect(Namespace(followup=True, verify=True, stdin=False))["records"][0]
    rows = record["metadata_pages"]
    if mutation == "count":
        rows[0]["projection"]["nonblank"] = True
    elif mutation == "before":
        rows[0]["visible_from"] = 2
    elif mutation == "duplicate":
        rows.append(rows[0])
    elif mutation == "omit":
        rows.pop()
    else:
        rows.reverse()
    with pytest.raises(ValueError):
        cli._check_steps(h, record, followup=True)
