"""Contradictory provider receipts must stop the dry run before another request."""

from decimal import Decimal

import pytest
import sop_dry_cost_replay as replay


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 1100},
        {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 1},
        {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": True},
        {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2.0},
        {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": -1},
        {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": None},
        {"prompt_tokens": 0, "completion_tokens": 0},
        {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    ],
)
def test_suspect_first_reply_blocks_ping(monkeypatch, usage):
    original = replay._message

    def reply(i, case):
        data = original(i, case)
        if i == 1:
            data["usage"] = usage
        return data

    monkeypatch.setattr(replay, "_message", reply)
    monkeypatch.setitem(replay.LIMITS, "suspect", "0.00001")
    count, status, records, bill = replay.trial("suspect")
    assert status == 1 and not records
    assert count == bill["attempts"] == 1
    assert bill["blocked_by"] == "model_usage_unknown" and bill["preflight"]["unknown_attempts"] == 1
    assert Decimal(bill["known_usd"]) == 0


def test_zero_usage_tool_reply_keeps_only_previous_known_cost(monkeypatch):
    original = replay._message

    def reply(i, case):
        data = original(i, case)
        if i == 2:
            data["choices"][0]["message"]["content"] = None
            data["usage"] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return data

    monkeypatch.setattr(replay, "_message", reply)
    count, status, records, bill = replay.trial("complete")
    assert status == 1 and not records
    assert count == bill["attempts"] == 2
    assert bill["blocked_by"] == "model_usage_unknown" and bill["unknown_attempts"] == 1
    assert Decimal(bill["known_usd"]) == Decimal("0.00042")


@pytest.mark.parametrize("total,known", [(1100, "0.00114"), (999, "0.00084")])
def test_partial_usage_keeps_only_consistent_counts(monkeypatch, total, known):
    original = replay._message

    def reply(i, case):
        data = original(i, case)
        if i == 3:
            data["usage"]["total_tokens"] = total
        return data

    monkeypatch.setattr(replay, "_message", reply)
    count, status, records, bill = replay.trial("usage_partial")
    assert status == 1 and count == 3 and records[0]["cost_incomplete"]
    assert bill["blocked_by"] == "model_usage_unknown" and bill["unknown_attempts"] == 1
    assert Decimal(bill["known_usd"]) == Decimal(known)


def test_consistent_total_and_omitted_total_both_pass(monkeypatch):
    original = replay._message

    def reply(i, case):
        data = original(i, case)
        if i % 2:
            data["usage"]["total_tokens"] = 1100
        return data

    monkeypatch.setattr(replay, "_message", reply)
    count, status, records, bill = replay.trial("complete")
    assert status == 0 and len(records) == 1 and count == 4
    assert bill["blocked_by"] is None and bill["unknown_attempts"] == 0
    assert Decimal(bill["known_usd"]) == Decimal("0.00168")


@pytest.mark.parametrize("issue", ["timeout", "suspect", "missing", "retry"])
def test_runner_tracks_only_the_unverified_attempts_in_this_diagnosis(issue):
    import io
    import json
    from unittest.mock import patch

    from fake_cluster import NS, FakeCluster

    from triage.budget import Budget
    from triage.kube import FakeRunner
    from triage.llm import LLMClient
    from triage.runner import diagnose_once

    client = LLMClient("https://offline.invalid", "synthetic", model="local", max_retries=int(issue == "retry"))
    valid = replay._message(4, "complete")

    def data(obj):
        return io.BytesIO(json.dumps(obj).encode())

    first = {
        "suspect": data({**valid, "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 1100}}),
        "missing": data({**valid, "usage": {}}),
        "timeout": TimeoutError,
        "retry": TimeoutError,
    }[issue]
    steps = [data(valid), first] + ([data(valid)] if issue == "retry" else []) + [data(valid)]
    with patch("triage.llm.urllib.request.urlopen", side_effect=steps), patch("triage.llm.time.sleep"):
        records = [
            diagnose_once(
                "text",
                client,
                FakeRunner(FakeCluster("healthy").handle),
                NS,
                "check",
                "2026-11-20T10:01:00Z",
                0.3,
                1.2,
                budget_factory=Budget,
            )
            for _ in range(3)
        ]
    before, abnormal, after = records
    assert "cost_incomplete" not in before and "cost_incomplete" not in after
    assert abnormal["cost_incomplete"] and abnormal["unreported_model_calls"] == 1
    assert abnormal["budget"]["model_retry_calls"] == int(issue == "retry")
    assert abnormal["cost_usd"] == (before["cost_usd"] if issue == "retry" else 0)
    assert client.complete_receipts == 2 + int(issue == "retry")
