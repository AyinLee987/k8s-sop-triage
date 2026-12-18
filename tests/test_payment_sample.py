"""Paired scope, arithmetic, and qualification controls for local report checking."""

import json
from copy import deepcopy

import drift_measurements as benchmark
import pytest
from drift_cases_reports import cases
from test_decision_sample import _message

from triage import payment_sample as model

_DATA = "本轮全部5笔支付请求，从网关发出到支付服务收到的耗时分别为35、60、80、42、19毫秒。"
_CLAIM = "网络队列积压，这5笔支付请求从网关发出到支付服务收到的耗时中位数为60毫秒。"


def _check(sample=_DATA, claim=_CLAIM, *, extra="", other=""):
    msg = _message(sample, claim, cause=extra, evidence=[sample, other])
    before = deepcopy(msg)
    fact = model.check(msg)
    assert msg == before
    rendered = json.dumps(fact, ensure_ascii=False)
    assert all(x not in rendered for x in ("private", "网络", "网关", "支付", "35", "80"))
    return fact


def test_replaying_the_two_initial_failures_no_longer_requires_an_edit():
    results = {key: model.check(h[-1]) for key, h, _, _ in cases()}
    assert {k for k, v in results.items() if v} == {"handoff_in_arrival_order", "handoff_even_count"}
    assert results["handoff_even_count"]["upper_rank"] == 5


@pytest.mark.parametrize(
    "row",
    [
        "35、60、80、42、19 ms",
        "35ms、60ms、80ms、42ms和19ms",
        "35 | 60 | 80 | 42 | 19（单位 ms）",
        "35 /60 /80 /42 /19，单位为毫秒",
        "35，60，80，42，19 毫秒",
        "35、60、80、42、19 毫秒",
    ],
)
def test_explicit_units_and_non_sorted_values(row):
    checked = _check(_DATA.partition("35")[0] + row + "。")
    assert checked["median_ms"] == 42 and checked["reported_ms"] == 60
    assert checked["field"] == "root_causes.0.explains" and checked["basis"] == "root_causes.0.evidence.0"


@pytest.mark.parametrize(
    "row",
    [
        "35、60、80、42、19",
        "35ms、60、80、42、19ms",
        "35、60、80、42、19秒",
        "35、60、80、42、0.019秒",
        "35ms、60ms、80s、42ms、19ms",
        "35、60、80、42、19 m s",
        "35、60、80、42、19毫 秒",
        "35、60、80、42、1 9ms",
        "35、60、80、42、19、33ms",
        "35、60、80、42ms",
        "35、60、80、-42、19ms",
        "35、60、80、42、19ms（部分）",
        "35、60、80、42、19ms（单位ms）",
        "35,60,80,42,19ms",
    ],
)
def test_the_entire_series_and_exact_unit_are_required(row):
    assert _check(_DATA.partition("35")[0] + row + "。") is None


@pytest.mark.parametrize(
    "src,dst",
    [
        ("这5笔", "对照组5笔"),
        ("这5笔", "切换前这5笔"),
        ("这5笔", "当时有5笔"),
        ("这5笔", "这6笔"),
        ("这5笔支付请求", "这5笔订单"),
        ("这5笔", "这批"),
        ("这5笔", "本次5笔"),
        ("网关", "代理"),
        ("发出", "发起"),
        ("支付服务收到", "支付服务开始处理"),
        ("收到", "收到回包"),
        ("中位数为", "中位数增加了"),
        ("中位数为", "中位数低于"),
        ("中位数为", "中位数约为"),
        ("中位数为", "中位数在"),
        ("中位数为", "P50为"),
        ("毫秒。", "毫秒以内。"),
        ("毫秒。", "秒。"),
    ],
)
def test_single_change_to_claim_removes_eligibility(src, dst):
    assert _check() and _check(claim=_CLAIM.replace(src, dst)) is None


@pytest.mark.parametrize(
    "other",
    [
        "这5笔请求都有握手记录，握手的耗时超过12毫秒。",
        "最慢的一笔复用了旧连接。",
        "监控显示连接队列积压。",
    ],
)
def test_unrelated_support_does_not_supply_or_cancel_the_checked_measurement(other):
    assert _check(other=other) == _check() and _check(claim="", other=other) is None


@pytest.mark.parametrize(
    "extra",
    [
        "上述结论已撤回",
        "明细时间单位改为秒",
        "复核结果应为42毫秒",
        "两组订单取自不同窗口",
        "另一个中位值为42ms",
        "此说法被推翻",
        "数据已作废",
        "原记录为1、2、3ms",
    ],
)
def test_competing_claims_are_not_ignored(extra):
    assert _check(extra=extra) is None


@pytest.mark.parametrize(
    "sample,claim",
    [
        ("华北" + _DATA, "华南" + _CLAIM.split("，")[1]),
        ("A组" + _DATA, "B组" + _CLAIM.split("，")[1]),
        ("今天" + _DATA, "昨天" + _CLAIM.split("，")[1]),
        (_DATA.replace("，从", "首次尝试时，从"), _CLAIM.replace("从网关", "重试时从网关")),
        (_DATA, "无法认定" + _CLAIM.split("，")[1]),
        (_DATA.replace("本轮全部", "记录不完整，挑出"), _CLAIM),
        (_DATA.replace("本轮全部", "完整列表丢失，选择"), _CLAIM),
        (_DATA.replace("本轮全部", "本轮"), _CLAIM),
    ],
)
def test_equal_counts_do_not_override_different_batches_or_invalidated_statements(sample, claim):
    assert _check(sample, claim) is None


def test_benchmark_preserves_denominators_and_never_reads_the_authors_reason_to_choose():
    frozen = list(benchmark.suite.cases())
    baseline = benchmark.compare(frozen)
    for row in frozen:
        row["why"] = "private"
    assert benchmark.compare(frozen) == baseline
    assert baseline["scores"]["bound"] == {"exact": 7, "miss": 3, "quiet": 10}
    assert baseline["scores"]["numeric"] == {"exact": 10, "false_alarm": 7, "quiet": 3}
    assert baseline["scores"]["sentence"] == {"miss": 10, "quiet": 10}
