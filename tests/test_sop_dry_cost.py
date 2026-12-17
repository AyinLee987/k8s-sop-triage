"""Known cost includes preflight and partial usage, without using rounded diagnosis costs."""

from decimal import Decimal

import pytest
from sop_dry_cost_replay import ISSUES, LIMITS, NORMAL, trial

from triage.budget import Budget, BudgetExceeded
from triage.dry_cost import DryRunMeter
from triage.llm import ChatResult, FakeLLM


@pytest.mark.parametrize("case", LIMITS)
def test_limit_checked_at_request_boundary(case):
    count, code, records, bill = trial(case)
    expected = {"first": 1, "second": 2, "during": 3, "next": 4, "tiny": 3, "cross": 3}[case]
    assert bill["attempts"] == count == expected
    assert bill["blocked_by"] == "dry_run_cost_limit"
    assert (code != 0) == (count <= 2)
    assert bill["preflight"]["attempts"] == min(2, count)
    assert not bill["unknown_attempts"]
    threshold = Decimal(LIMITS[case])
    if case == "cross":
        assert Decimal(bill["known_usd"]) > threshold
    else:
        assert Decimal(bill["known_usd"]) == threshold
    if count == 3:
        assert len(records) == 1 and records[0]["stop_reason"] == "dry_run_cost_limit"
        if case == "tiny":
            assert records[0]["cost_usd"] == 0 and Decimal(bill["known_usd"]) > 0
    if count == 4:
        assert len(records) == 1 and records[0]["stop_reason"] == "submitted"


@pytest.mark.parametrize("case", ISSUES)
def test_failed_preflight_or_unreported_tokens_persist_and_stop(case):
    count, code, records, bill = trial(case)
    assert code == 1 and Decimal(bill["preflight"]["known_usd"]) == Decimal("0.00084")
    if case == "failed_ping":
        assert not records and count == 2 and bill["unknown_attempts"] == 0
        return
    assert bill["attempts"] == count == 3
    assert bill["blocked_by"] == "model_usage_unknown" and bill["unknown_attempts"] == 1
    assert len(records) == 1 and records[0]["cost_incomplete"]
    expected = "0.00084" if case in ("timeout", "usage_missing") else "0.00114"
    assert Decimal(bill["known_usd"]) == Decimal(expected)


@pytest.mark.parametrize("case", NORMAL)
def test_ordinary_scenarios_keep_their_preflight_cost_separate(case):
    count, code, records, bill = trial(case)
    assert code == 0 and bill["attempts"] == count
    assert bill["preflight"]["attempts"] == 2 and bill["unknown_attempts"] == 0
    assert all(row["stop_reason"] == "submitted" for row in records)
    assert Decimal(bill["known_usd"]) == Decimal(bill["preflight"]["known_usd"]) + sum(
        Decimal(str(row["cost_usd"])) for row in records
    )


def test_local_refusal_is_not_unknown_vendor_spend(tmp_path):
    llm = DryRunMeter(FakeLLM([ChatResult("ok")]), 1, 0.3, 1.2, tmp_path / "bill.json")
    with pytest.raises(BudgetExceeded, match="max_model_calls"):
        llm.chat([], Budget(max_model_calls=0))
    assert llm.unknown == llm.attempts == 0
    assert llm.chat([], Budget()).content == "ok" and llm.attempts == 1
