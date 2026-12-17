"""Each explicit chat retry must be charged at the transport boundary."""

from unittest.mock import patch

import pytest
from sop_retry_budget_replay import ERRORS, control, run

from triage.budget import Budget, BudgetExceeded
from triage.llm import LLMClient


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize("issue", ERRORS)
@pytest.mark.parametrize("cap", [1, 2, 3])
def test_no_attempt_or_backoff_past_the_model_ceiling(cap, issue, child):
    outcome, row = run([issue, issue], cap=cap, child=child)
    assert outcome == ("ok" if cap == 3 else "max_model_calls")
    assert row["sent"] == row["charged"] == cap
    assert row["sleep_steps"] == row["retries"] == cap - 1
    assert row["usage"] == (12 if cap == 3 else 0)


@pytest.mark.parametrize("child", [False, True])
@pytest.mark.parametrize(
    "case,reason,sent",
    [
        ("zero", "max_model_calls", 0),
        ("immediate", "ok", 1),
        ("permanent", "model_http_400", 1),
        ("no_retry", "model_http_503", 1),
        ("deadline", "deadline_during_model_retry", 1),
        ("local_max", "model_http_503", 3),
    ],
)
def test_non_retryable_expired_and_per_chat_limit(case, reason, sent, child):
    errors, kw = control(case)
    outcome, row = run(errors, child=child, **kw)
    assert outcome == reason
    assert row["sent"] == row["charged"] == sent
    assert row["sleep_steps"] == row["retries"] == max(0, sent - 1)


def test_delay_which_overruns_the_deadline_never_charges_a_second_request():
    budget = Budget(started=0, total_seconds=10)
    client = LLMClient("https://offline.invalid", "synthetic", model="offline")
    times = iter([0, 0, 0, 12])
    with (
        patch("triage.llm.urllib.request.urlopen", side_effect=TimeoutError) as transport,
        patch("triage.llm.time.monotonic", side_effect=lambda: next(times)),
        patch("triage.llm.time.sleep") as sleep,
        pytest.raises(BudgetExceeded, match="^deadline$"),
    ):
        client.chat([], budget)
    assert budget.model_calls == transport.call_count == 1
    assert budget.model_retry_calls == 0
    sleep.assert_called_once_with(2)
