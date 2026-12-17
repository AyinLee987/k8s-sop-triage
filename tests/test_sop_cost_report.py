"""Costs and diagnostics have different denominators. Old budgets did not count retries."""

from copy import deepcopy

import pytest

from triage.report import render


def _row(rep, paid=0.001, **kw):
    return {
        "scenario": "example",
        "split": "dev",
        "arm": "code",
        "rep": rep,
        "diagnosis": {"status": "undetermined", "cause_category": "other", "cause": ""},
        "grade": {"correct": rep == 1},
        "usage": {"prompt_tokens": 95, "completion_tokens": 5},
        "budget": {
            "wall_seconds": 2,
            "model_calls": 2,
            "model_retry_calls": 1,
            "tool_calls": 4,
            "duplicate_calls": 1,
        },
        "cost_usd": paid,
        **kw,
    }


def _example():
    return [
        _row(1),
        _row(2, paid=0.002, unreported_model_calls=1, cost_incomplete=True),
        _row(3, paid=0.004, env_failure="unavailable"),
        {"scenario": "example", "split": "dev", "arm": "code", "rep": 4, "env_failure": "no setup"},
    ]


def test_charges_on_invalid_runs_are_still_counted_but_never_change_the_accuracy_denominator():
    sample = _example()
    original = deepcopy(sample)
    text = render(sample)
    assert "| example |  | 1/2，环境失败 2 |" in text
    assert "4 条记录中有 3 条提供费用，已知费用合计 USD 0.00700" in text
    assert "环境失败记录的已知费用为 USD 0.00400" in text
    assert "3 次模型调用，另有 3 次显式重试" in text
    assert "1 条记录费用不完整" in text and "用量未知的模型请求有 1 次" in text
    assert "| code | 2 | 2.0 | 4.0 | 1.0 | 1.0 | 100 | 0.00300 |" in text
    assert sample == original


def test_combine_old_and_new_attempt_semantics_and_keep_small_known_amounts():
    old = _row(1, paid=0.000001)
    del old["budget"]["model_retry_calls"]
    text = render([old, _row(2, paid=0.000002)])
    assert "3 次模型调用，另有 1 次显式重试" in text
    assert "1 条旧记录未区分重试" in text
    assert "已知费用合计 USD 0.000003" in text
    assert "| code | 2 | 2.0 | 4.0 | 1.5 |" in text


@pytest.mark.parametrize("invalid", [-1, False, "nan", None, float("nan"), float("inf")])
def test_invalid_charge_is_not_a_credit_or_a_known_zero(invalid):
    text = render([_row(1, paid=0), _row(2, paid=invalid), _row(3, paid=0.1)])
    assert "3 条记录中有 2 条提供费用，已知费用合计 USD 0.10000" in text
    assert "1 条记录费用不完整" in text


def test_mixed_records_with_a_missing_charge():
    record = _row(1)
    del record["cost_usd"]
    text = render([record])
    assert "1 条记录中有 0 条提供费用" in text
    assert "1 条记录费用不完整" in text
    assert "1 条记录费用不完整" not in render([])
