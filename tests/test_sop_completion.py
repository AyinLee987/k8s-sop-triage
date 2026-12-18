"""A nonterminal receipt cannot authorize a read, a final verdict or a further paid attempt."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from sop_completion_replay import CONTROLS, DAMAGED, ROUTES, response, trial

from triage.budget import Budget, BudgetExceeded
from triage.dry_cost import DryRunMeter
from triage.llm import LLMClient


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mode", DAMAGED)
def test_interrupted_packet_cannot_drive_a_later_choice(route, mode):
    assert trial(route, mode) == {
        "accepted": False,
        "blocked": True,
        "attempts": 1,
        "reads": 13 if route == "direct" else 0,
        "unknown": 0,
        "tokens": 1100,
        "stop": "model_invalid_response",
    }


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mode", CONTROLS)
def test_complete_and_legacy_replies_still_work(route, mode):
    result = trial(route, mode)
    assert result["accepted"] and not result["blocked"]
    assert result["attempts"] == (2 if route == "read" else 1)
    assert result["reads"] == {"read": 1, "direct": 13, "submit": 0}[route]


@pytest.mark.parametrize("route", ROUTES)
def test_missing_usage_and_broken_choice_are_both_recorded(route):
    result = trial(route, "length", usage=False)
    assert result["blocked"] and result["unknown"] == 1 and result["tokens"] == 0
    assert result["stop"] == "model_invalid_response" and result["attempts"] == 1


@pytest.mark.parametrize("where", ["choice", "message"])
@pytest.mark.parametrize(
    "patch_values",
    [
        {"finish_reason": False},
        {"finish_reason": 0},
        {"finish_reason": []},
        {"finish_reason": {}},
        {"refusal": True},
        {"refusal": []},
        {"refusal": {}},
        {"error": 0},
        {"error": []},
        {"function_call": {}},
    ],
)
def test_rejection_keeps_cost_but_prevents_future_calls(tmp_path, where, patch_values):
    data = response("read", "complete")
    choice = data["choices"][0]
    (choice if where == "choice" else choice["message"]).update(patch_values)
    budget = Budget()
    client = LLMClient("https://example.invalid", "unused", "local-test", max_retries=0)
    meter = DryRunMeter(client, 1, 0.30, 1.20, tmp_path / "receipt.json")
    with patch.object(client, "_post", return_value=data) as post:
        for _ in range(2):
            with pytest.raises(BudgetExceeded, match="^model_invalid_response$"):
                meter.chat([], budget)
    assert post.call_count == budget.model_calls == meter.attempts == 1
    assert meter.known == Decimal("0.00042") and not meter.unknown
