"""A report question cites only the evidence visible by its own submission."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_cart_burst import _group
from test_decision_series import EXACT, _pending, root
from test_drift_answer_evidence import _card, _page, _rows
from test_drift_stream_replay import _OFFLINE, _steps

from scripts import decision_drift as cli
from scripts import drift_stream_replay
from triage import decision_drift as drift


def _report(monkeypatch, rows):
    original = deepcopy(rows)
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [(None, rows)])
    packet = cli.collect(Namespace(stdin=False, verify=True))
    (record,) = packet["records"]
    text = cli.render(packet)
    assert original == rows
    assert "answer_evidence" not in drift.pending(rows[:-2], compacted=False)
    assert record.get("answer_evidence") == drift.pending(rows, compacted=False).get("answer_evidence")
    for private in (
        "private",
        "visa_electron",
        "paymentservice",
        "shippingservice",
        "rpc error",
        "tool_call",
        "frontend-",
    ):
        assert private not in text + json.dumps(packet)
    return record, text


def test_visible_refusal_is_not_a_verdict_and_the_source_is_not_an_error_arrival(monkeypatch):
    rows = _rows()
    record, text = _report(monkeypatch, rows)
    assert record["answer_evidence"] == {
        "kind": "card_rejection",
        "turn": 2,
        "field": "root_causes.1.explains",
        "issued": 1,
        "visible_from": 2,
        "completion_lines": [2],
        "error_line": 1,
        "shown": 2,
        "omitted": 3,
        "slow": 14,
        "http_5xx": 1,
        "slow_without_http_5xx_min": 13,
    }
    assert "待复核的判断" in text and "第 2 轮提交 root_causes.1.explains" in text
    assert "#1 的日志从第 2 轮起可见" in text and "第 1 行拒卡和第 2 行下单 500 属于同一请求" in text
    assert "另有 3 行未展示" in text and "至少 13 个慢请求未返回 5xx" in text
    assert "监控窗口" in text and "共同依赖" in text and "证据不足" in text
    assert "的报错" not in text and not record["errors"]
    record["answer_evidence"]["issued"] = 2
    with pytest.raises(ValueError):
        cli._check_steps(rows, record)


def test_same_page_witnesses_do_not_backdate_to_an_earlier_arrival(monkeypatch):
    error, done = _card()
    rows = _rows(True, _page(done), _page(error), _page(error, done), _page(error, done))
    record, text = _report(monkeypatch, rows)
    assert "第 5 轮提交" in text and "#3 的日志从第 4 轮起可见" in text
    assert record["first"][0]["turn"] == 5
    for i in range(1, len(rows) - 1, 2):
        assert "answer_evidence" not in drift.locate(rows[: i + 1], compacted=False)


@pytest.mark.parametrize("condition,expected", [("ordered", 0), ("partial", 2), ("late", 4), ("absent", 4)])
def test_distinct_cart_failures_and_unpaired_count_are_page_local(monkeypatch, condition, expected):
    items = _group(3, 3, 4, 5)
    if condition == "partial":
        items = items[:4] + items[5::2]
    if condition == "late":
        items = items[1::2] + items[::2]
    if condition == "absent":
        items = items[1::2]
    record, text = _report(monkeypatch, _rows(False, _page(*items)))
    assert record["answer_evidence"]["unpaired"] == expected
    assert "4 笔 GET /cart 返回 500" in text and "完成行本身不能确定故障服务" in text
    assert "至少 14 个慢请求未返回 5xx" in text and "拒卡" not in text and "单次" not in text
    assert ("未匹配到" in text) == bool(expected)
    if expected:
        assert f"有 {expected} 笔未匹配到同一请求更早的错误行" in text
    if condition == "ordered":
        assert "第 2、4、6、8 行" in text and "至" not in text.split("行有 4 笔")[0]
    if condition == "absent":
        assert "第 1 至 4 行" in text


def test_same_count_on_a_different_page_cannot_supply_an_error_line(monkeypatch):
    items = _group(3, 3, 4, 5)
    record, text = _report(monkeypatch, _rows(False, _page(*items[1::2]), _page(*items)))
    assert record["answer_evidence"]["unpaired"] == 4
    assert "#1 的日志从第 2 轮起可见" in text and "第 3 轮提交" in text


def test_median_is_linked_to_its_own_list_even_after_log_evidence(monkeypatch):
    rows = _rows()[:-1] + [_pending(root(explains=EXACT))]
    record, text = _report(monkeypatch, rows)
    assert "answer_evidence" not in record
    assert "root_causes.0.evidence.1 共 7 个数" in text
    assert "排序后第 4 个为 173 毫秒" in text and "报告写 157 毫秒" in text
    assert "拒卡" not in text


def test_stream_check_rejects_missing_early_or_mutated_source_even_on_a_tied_event():
    issue = {"turn": 3, "issued": 1, "visible_from": 2}
    offline = dict(_OFFLINE, answer_evidence=issue)
    steps = _steps()
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, offline)
    steps[-1][0]["answer_evidence"] = issue
    assert drift_stream_replay.check(steps, offline)["answer_sources"] == 1
    steps[1][0]["answer_evidence"] = issue
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, offline)
    del steps[1][0]["answer_evidence"]
    steps[-1][0]["answer_evidence"] = {**issue, "issued": True}
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, offline)
