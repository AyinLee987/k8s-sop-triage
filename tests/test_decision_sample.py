"""Complete samples for the same payment interval. No inference about the actual cause."""

import json
from copy import deepcopy
from statistics import median

import pytest
from drift_cases_reports import cases

from triage import decision_sample, decision_series

_LIST = "全部5单，扣款请求发出→支付服务收到的间隔为192、86、164、109、118 毫秒。"
_CLAIM = "这5单从扣款请求发出到支付服务收到的实测中位数为164 ms。"


def _message(data=_LIST, statement=_CLAIM, **other):
    root = {"object": "private", "evidence": [data], "explains": statement, **other}
    return {"role": "assistant", "content": json.dumps({"root_causes": [root]}, ensure_ascii=False)}


def _read(msg):
    before = deepcopy(msg)
    result = decision_sample.check(msg)
    assert before == msg
    text = json.dumps(result, ensure_ascii=False)
    for word in ("private", "扣款", "支付", "192", "86", "109"):
        assert word not in text
    return result


def test_recalculation_requires_no_edit_and_accepts_only_a_single_actual_statement():
    msg = _message()
    assert _read(msg) == {
        "count": 5,
        "rank": 3,
        "median_ms": 118,
        "reported_ms": 164,
        "field": "root_causes.0.explains",
        "basis": "root_causes.0.evidence.0",
    }
    assert decision_series.preview(msg) is None
    assert _read(_message(statement=_CLAIM.replace("164", "118"))) is None


@pytest.mark.parametrize(
    "data",
    [
        _LIST.replace("全部", "仅摘录"),
        _LIST.replace("全部", "最慢"),
        _LIST.replace("全部", ""),
        _LIST.replace("5单", "6单"),
        _LIST.replace("118", ""),
        _LIST.replace("118", "1180、118"),
        _LIST.replace("192", "19 2"),
        _LIST.replace("毫秒", "秒"),
        _LIST.replace("毫秒", "ms左右"),
        _LIST.replace("192", "-192"),
        _LIST.replace("192", "1.92"),
        _LIST.replace("192", "1,192"),
        _LIST.replace("请求发出", "请求发起"),
        _LIST.replace("服务收到", "服务处理完成"),
        _LIST.replace("订单", "订单") + "（只选成功交易）",
        None,
        [],
    ],
)
def test_partial_different_or_ambiguous_rows_are_unknown(data):
    assert _read(_message(data)) is None


@pytest.mark.parametrize(
    "claim",
    [
        _CLAIM.replace("5单", "6单"),
        _CLAIM.replace("5单", "5次"),
        _CLAIM.replace("中位数", "P50"),
        _CLAIM.replace("为164", "约为164"),
        _CLAIM.replace("实测", "估算"),
        _CLAIM.replace("ms", "s"),
        _CLAIM.replace("请求发出", "请求发起"),
        _CLAIM.replace("收到", "接收"),
        "旧报告声称" + _CLAIM,
        _CLAIM + "此说法已撤回。",
        _CLAIM.replace("这5单", "B组这5单"),
        _CLAIM.replace("支付服务收到", "收到回执"),
        _CLAIM.replace("164", "16 4"),
        _CLAIM + "？",
        None,
        5,
    ],
)
def test_the_claim_has_to_refer_to_the_same_complete_transfer(claim):
    assert _read(_message(statement=claim)) is None


@pytest.mark.parametrize(
    "other",
    [
        {"evidence": [_LIST, _LIST]},
        {"evidence": [_LIST, "另有一组5单"]},
        {"cause": _CLAIM},
        {"cause": "只列最慢的5单"},
        {"cause": "下述为示例"},
        {"cause": "测量已撤回"},
        {"confidence": "仅作参考"},
        {"extra": "another group"},
        {"cause": None},
    ],
)
def test_competing_or_retracted_statements_abstain(other):
    assert _read(_message(**other)) is None


def test_unmarked_samples_and_repeated_values_match_an_independent_arithmetic_oracle():
    for series in ([11, 11, 7], [12, 4, 1, 4], [21, 0, 1, 1, 1, 19, 99], [15, 22, 31, 22, 22, 50]):
        n = len(series)
        values = "/".join(map(str, series))
        fact = f"共{n}笔，支付请求发出→支付收到分别为{values} ms"
        claim = f"这{n}笔支付请求发出至支付收到的中位数是500毫秒。"
        result = _read(_message(fact, claim))
        assert result["median_ms"] == median(series)
        if not n % 2:
            assert (result["rank"], result["upper_rank"]) == (n // 2, n // 2 + 1)
    assert (
        _read(
            _message(
                "全部4单，支付请求发出到支付收到为1/2/4/7ms。",
                "这4单支付请求发出到支付收到的中位数为7ms。",
            )
        )
        is None
    )


@pytest.mark.parametrize(
    "extra",
    ["两组订单不同", "本轮取十分钟，本次取整小时", "结论已被推翻，仅供反例", "明细单位标反，实际为秒"],
)
def test_counterstatements_or_changes_of_scope_in_summary_are_not_ignored(extra):
    msg = _message()
    msg["content"] = json.dumps({**json.loads(msg["content"]), "explanation": extra})
    assert _read(msg) is None


def test_time_scopes_are_not_interchangeable_and_units_are_not_reassembled():
    assert _read(_message("本轮" + _LIST, _CLAIM.replace("这", "本次全部"))) is None
    assert _read(_message("本轮" + _LIST, _CLAIM.replace("这", "本轮全部")))
    assert _read(_message(statement=_CLAIM.replace("ms", "m s"))) is None
    assert _read(_message(_LIST.replace("毫秒", "毫 秒"))) is None


def test_text_outside_the_one_final_report_never_authorizes_a_claim():
    msg = _message()
    fence = chr(96) * 3
    block = fence + "json\n" + msg["content"] + "\n" + fence
    assert _read({**msg, "content": block}) == _read(msg)
    for text in ("旧说法\n" + block, block + "\n撤回", block + "\n" + block, block[:-1], "[]", "", None):
        assert _read({**msg, "content": text}) is None
    assert _read({**msg, "role": "user"}) is None
    assert _read({**msg, "tool_calls": [{}]}) is None


def test_two_frozen_numeric_failures_are_distinct_from_the_other_six_report_cases():
    details = {name: decision_sample.check(h[-1]) for name, h, _, _ in cases()}
    assert {k for k, v in details.items() if v} == {"handoff_in_arrival_order", "handoff_even_count"}
    even = details["handoff_even_count"]
    assert even["field"].endswith(".cause") and even["rank"] == 4 and even["upper_rank"] == 5
    assert even["median_ms"] == 128 and even["reported_ms"] == 147
