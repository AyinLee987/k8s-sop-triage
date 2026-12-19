"""A page count is not proof the failed request would have seen those rows."""

from argparse import Namespace

import pytest
from test_decision_log_time import _END, _time
from test_drift_first_followup import _read
from test_drift_prefix_logs import _later
from test_tool_localization_query import _raw

from scripts import decision_drift as cli


def test_time_error_and_visible_log_page_have_separate_clocks(monkeypatch, capsys):
    source = _time({**_END, "filter": "other text"})
    first = _later(filter=None)
    first["result"]["data"] = first["result"]["data"].replace("other text", "unrelated")
    h = _raw([source], [first], [_later()])["messages"]
    [initial], text = _read(h, monkeypatch, capsys, 2)
    assert "log_pages" not in initial and "未核实后查" in text
    [partial], text = _read(h, monkeypatch, capsys, 3)
    [start] = partial["log_pages"]
    assert start["issued"] == 2 and start["hits"] == 0 and "0 行符合原文字条件" in text
    assert "时间覆盖" in text and "首次看到通过" not in text
    [later], text = _read(h, monkeypatch, capsys)
    a, b = later["log_pages"]
    assert a == start and b["issued"] == 3 and b["first_text"]
    assert "第 4 轮在同名 Pod 后查 #3 首次看到通过" in text and "未核实后查" not in text
    assert "other text" not in text


@pytest.mark.parametrize(
    "params,wording",
    [
        ({"filter": None}, "原请求没有文字条件"),
        ({"filter": None, "exclude_filter": "absent"}, "按原排除条件"),
        ({"filter": "some.*"}, "未能核对原文字条件"),
    ],
)
def test_keep_filter_scenarios_distinct(monkeypatch, capsys, params, wording):
    h = _raw([_time({**_END, **params})], [_later()])["messages"]
    [item], text = _read(h, monkeypatch, capsys)
    assert wording in text and "绝对起止时间" in text and item["log_pages"][0]["first_rows"]


@pytest.mark.parametrize("problem", ["source", "count", "time", "missing", "duplicate"])
def test_bad_log_link_fails_verification(monkeypatch, problem):
    h = _raw([_time()], [_later()])["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("example", h)])
    report = cli.collect(Namespace(followup=True, verify=True, stdin=False))
    row = report["records"][0]
    row["archive_by_issued"] = [2, 1]
    view = cli._compact_verified(report, followup=True)
    [item] = view["records"][0]["followups"]
    assert item["archive"] == 2 and item["log_pages"][0]["archive"] == 1
    assert "#2（归档 #1）" in cli._render_verified(view, report)
    pages = row["log_pages"]
    if problem == "source":
        pages[0]["prior_issued"] = 2
    elif problem == "count":
        pages[0]["shown"] = True
    elif problem == "time":
        pages[0]["visible_from"] = 4
    elif problem == "missing":
        pages.clear()
    else:
        pages.append(pages[0])
    with pytest.raises(ValueError):
        cli._check_steps(h, row, followup=True)
