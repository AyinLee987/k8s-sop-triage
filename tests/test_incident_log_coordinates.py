"""Single-incident source coordinates from generated records and synthetic logs."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_incident_overview import _page
from test_log_assertions import sample
from test_trajectory_draft import load, prepare_one
from test_visible_failures import CODE, POD, logs, pair, record

from triage import incident_overview, log_assertions, reviewer, trajectory


def _parallel(marked=False):
    good = logs(pair("good", **{CODE: 200})[1])
    bad = logs(*pair("bad"))
    raw = record([good, good, bad], obj="frontend")
    raw["tool_calls"] = raw["tool_calls"][1:] + raw["tool_calls"][:1]
    report = json.loads(raw["result"])
    if marked:
        raw.update(prompt_version="v4", log_assertion_mode=log_assertions.MODE)
        report["not_causes"][0]["why"] = "private-context [[log:none:paired_errors:all_visible]]"
    report["not_causes"] *= 4
    report["explanation"] = "private-context"
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)
    return raw


@pytest.mark.parametrize("marked", [True, False])
def test_reverse_arrival_and_independent_archive_order_do_not_hide_the_fourth_claim(tmp_path, marked):
    raw = _parallel(marked)
    saved = deepcopy(raw)
    src, batch, spec = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert all(text.count(f"`not_causes.{i}.why`") == 1 for i in range(4))
    assert "第 1 轮发起，第 2 轮可见" in text
    assert ("第 2 轮排除理由末尾的日志标记" in text) == marked
    assert "发出 #3，回包 #1，归档调用 #2" in text
    assert text.count("第 1 行错误记录与第 2 行完成记录") == (1 if marked else 4)
    assert "轨迹规则提示 4 项" in text and "其余 1 项" not in text
    assert spec.exists() == (not marked)
    assert not any(
        s in text for s in (POD, "private-context", "private detail", "private-browser", "日志无错误")
    )
    assert load(src) == saved == raw
    packet = load(batch / "packets" / f"{spec.parent.name}.json")
    assert packet == reviewer.packet(trajectory.review(raw), spec.parent.name)


def test_tag_only_is_scoped_to_the_marker_and_the_matching_page(tmp_path):
    done = pair()[1]
    raw = sample(logs(pair("another", **{CODE: 503})[1]), logs(done))
    _, batch, spec = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert "第 3 轮排除理由末尾的日志标记 `not_causes.0.why`" in text
    assert "发出 #2，回包 #2，归档调用 #2" in text
    assert "第 2 轮发起，第 3 轮可见" in text
    assert "1 笔请求返回 HTTP 500" in text and "第 1 行完成记录" in text
    assert "错误记录与" not in text and "private-reason" not in text
    assert not spec.exists()


def test_omitted_lines_are_not_observed_failures(tmp_path):
    first = logs(pair("ok", **{CODE: 200})[1], omitted=17)
    second = logs(pair("ok2", **{CODE: 200})[1])
    raw = record([first, second], obj="frontend")
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch).partition("## 用来排除服务")[2]
    assert "第 2 轮 `not_causes.0.why`" in text
    assert "发出 #1，回包 #2，归档调用 #1" in text
    assert "另省略 17 行" in text
    assert "哪些排除理由" not in _page(batch)


@pytest.mark.parametrize(
    "invalid", ["different-request", "missing-reply", "other-pod", "qualified", "same-request-other-page"]
)
def test_do_not_invent_counterevidence(tmp_path, invalid):
    err, done = pair()
    raw = record([logs(err, done)], obj="frontend")
    if invalid == "different-request":
        raw = record([logs(err, pair("different")[1])], obj="frontend")
    elif invalid == "missing-reply":
        raw["messages"].pop(1)
    elif invalid == "other-pod":
        raw = record([logs(err, done)], obj="frontend-other")
    elif invalid == "qualified":
        raw = record([logs(err, done)], obj="frontend", why="样本中没有数据库错误")
    else:
        raw = record([logs(err)], [logs(done)], obj="frontend")
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert "哪些排除理由" not in text
    assert "错误记录与" not in text


def test_unlinked_ordinals_are_never_inferred_from_array_offsets():
    raw = _parallel()
    assert incident_overview._log_ordinals(raw) == {1: (2, 2), 2: (3, 1), 3: (1, 3)}
    raw["tool_calls"][0]["tool_call_id"] = raw["tool_calls"][1]["tool_call_id"]
    assert incident_overview._log_ordinals(raw) == {}
    assert "发出" not in incident_overview._receipt(1, {})
