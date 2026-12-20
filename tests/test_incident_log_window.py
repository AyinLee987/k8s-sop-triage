"""Show surviving request bounds beside the corresponding source, without claiming time coverage."""

from copy import deepcopy

import pytest
from test_decision_log_time import _BOTH, _END, _START, _time
from test_drift_after_time import _open
from test_drift_endpoint_followup import _drive
from test_drift_log_followup_prompt import _read
from test_drift_prefix_logs import _later
from test_drift_verified_prompt import _tails
from test_incident_drift_evidence import _history, _links
from test_incident_drift_later import _TITLE, _render
from test_log_arguments import FIXED, SECRET
from test_log_followup_defaults import _omit

from scripts import drift_prefix_logs as cli
from scripts import incident_drift as incident
from triage import drift_log_followup


def _unbounded():
    item = _later(start_time=None, end_time=None)
    saved = item["result"]
    saved["data"] = saved["data"].replace(
        "None (UTC) to None (UTC)", "None (fetching logs available via `kubectl logs`)"
    )
    return item


def _rolling():
    item = _later(start_time="-300", end_time=None)
    saved = item["result"]
    saved["data"] = saved["data"].replace("to None (UTC)", "to now (UTC)")
    return item


def test_two_identical_text_matches_can_have_different_remaining_conditions(tmp_path):
    cases = [_history([_time()], [p]) for p in (_open(), _unbounded())]
    for i in range(len(cases)):
        (tmp_path / str(i)).mkdir()
    kept, removed = (_render(tmp_path / str(i), raw).split(_TITLE)[1] for i, raw in enumerate(cases))
    assert "保留了原起点" in kept and "撤掉了原起点" in removed
    for text in kept, removed:
        assert "展示行中 1 行符合原文字条件" in text and "无法确认时间覆盖" in text
        assert "撤掉了原终点" not in text
    [a], [b] = (_links(raw)[0] for raw in cases)
    assert drift_log_followup.notes([a]) == drift_log_followup.notes([b])


@pytest.mark.parametrize(
    "source,later,expected",
    [
        (_END, _open, "保留了原起点"),
        (_START, _open, "撤掉了原终点"),
        (_START, _later, "保留了原终点"),
        (_END, _rolling, "绝对起点改成了相对起点"),
        ({**_END, "start_time": "-300"}, _later, "相对起点改成了绝对起点"),
        ({**_END, "start_time": "-300"}, _rolling, "沿用原回看时长，起点随查询时间移动"),
        ({**_END, "start_time": "-60"}, _rolling, "更改了回看时长，起点随查询时间移动"),
        ({**_END, "start_time": "2025-01-01T08:00:00.100+08:00"}, _later, "原起点的写法有变化"),
        ({**_START, "end_time": "2025-01-01T00:01:05Z"}, _later, "原终点的写法有变化"),
    ],
)
def test_cli_and_handoff_explain_parameters_without_claiming_different_instants(source, later, expected):
    [page], _ = _links(_history([_time(source)], [later()]))
    before = deepcopy(page)
    for text in cli.describe(page), incident._render([page]):
        assert expected in text and "时间覆盖" in text
        assert all(private not in text for private in ("2025-", "-300", FIXED["pod_name"], SECRET))
    assert page == before


def test_siblings_compare_their_own_conditions_even_when_the_page_is_shared():
    raw = _history([_time(_END), _time(_START), _time(_BOTH)], [_open()])
    _omit(raw["messages"][6], ("end_time",))
    pages, _ = _links(raw)
    assert len(pages) == 3
    text = incident._render(pages)
    assert text.count("同名 Pod 日志展示") == 1
    sections = [line for line in text.splitlines() if "对照发出" in line]
    assert "#1" in sections[0] and "保留了原起点" in sections[0]
    assert "#2" in sections[1] and "撤掉了原终点" in sections[1]
    assert "#3" in sections[2] and "未指定终点" in sections[2]
    assert "撤掉" not in sections[2] and "保留" not in sections[2]


def test_three_by_three_ties_still_fit_the_original_prompt_budget():
    stream = _drive([_time() for _ in range(3)], [_later() for _ in range(3)])
    next(stream)
    observer, h, _ = next(stream)
    tails = _tails(h, _read(observer, h))
    assert len(tails) == 3 and all(t.count("时间参数报错") == 3 for t in tails)
    assert sum(len(t.encode()) for t in tails) <= 1024
