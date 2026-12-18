"""Ambiguous receipts stop spend, while a valid bill survives a damaged message."""

import http.client
import io
import json
from decimal import Decimal
from unittest.mock import patch

import pytest
import sop_dry_cost_replay as dry
from sop_overfit_cost_replay import trial
from sop_overfit_receipt_replay import _ACTION, cases, envelope

from triage.budget import Budget, BudgetExceeded
from triage.dry_cost import DryRunMeter
from triage.llm import LLMClient


@pytest.mark.parametrize("backend", ["fake", "real"])
@pytest.mark.parametrize(
    ("group", "index"), [(g, i) for g, items in cases().items() for i in range(len(items))]
)
def test_one_http_request_and_one_graceful_record(backend, group, index):
    result = trial(backend, "first", reply=cases()[group][index])
    charged = group in ("shape", "control")
    assert result["sent"] == result["records"] == 1
    assert result["resets"] == int(backend == "real")
    assert result["status"] == result["protocol"] == int(group != "control")
    assert result["blocked"] == ("experiment_cost_limit" if group == "control" else "model_invalid_response")
    assert result["unknown"] == int(not charged)
    assert Decimal(result["known"]) == (Decimal("0.00042") if charged else 0)


@pytest.mark.parametrize("group", ["duplicate", "shape", "damaged"])
def test_reset_failure_keeps_its_exit_code_and_both_issues(group):
    result = trial("real", "normal", reply=cases()[group][0], reset_failure=True)
    assert result["resets"] == result["reported_reset_failures"] == result["records"] == result["protocol"] == 1
    assert result["status"] == 2


@pytest.mark.parametrize("bad_at", [1, 2, 3, 4])
def test_same_guard_in_dry_run_preflight_and_repeated_diagnoses(monkeypatch, bad_at):
    original = dry._message

    def reply(i, case):
        current = original(i, case)
        if i == bad_at:
            current["choices"] = [None]
        return current

    monkeypatch.setattr(dry, "_message", reply)
    count, status, records, bill = dry.trial("two_reps")
    assert status == 1 and count == bad_at and bill["blocked_by"] == "model_invalid_response"
    assert not bill["unknown_attempts"] and Decimal(bill["known_usd"]) == bad_at * Decimal("0.00042")
    if bad_at <= 2:
        assert not records
    else:
        assert len(records) == 1
        assert records[0]["stop_reason"] == "model_invalid_response" and "cost_incomplete" not in records[0]


def _client():
    return LLMClient("https://offline.invalid", "test-only", model="offline", max_retries=0)


@pytest.mark.parametrize("damaged", [b"not-json", http.client.IncompleteRead(b"private-protocol-marker")])
def test_malformed_reply_cannot_inherit_usage_from_previous_call(tmp_path, damaged):
    llm = DryRunMeter(_client(), 1, 0.3, 1.2, tmp_path / "bill.json")
    second = io.BytesIO(damaged) if isinstance(damaged, bytes) else damaged
    with patch("triage.llm.urllib.request.urlopen", side_effect=[io.BytesIO(envelope()), second]) as mocked:
        assert llm.chat([], Budget()).tool_calls
        for _ in range(2):
            with pytest.raises(BudgetExceeded, match="^model_invalid_response$"):
                llm.chat([], Budget())
    assert mocked.call_count == llm.attempts == 2
    assert llm.unknown == llm.complete_receipts == 1
    assert llm.known == Decimal("0.00042")


@pytest.mark.parametrize(
    "change",
    [
        {"role": "tool"},
        {"content": False},
        {"tool_calls": "broken"},
        {"tool_calls": [json.loads(_ACTION)] * 2},
        {"tool_calls": [{"id": "x", "function": None}]},
        {"tool_calls": [{"id": "", "function": {"name": "x", "arguments": "{}"}}]},
    ],
)
def test_invalid_tool_shape_cannot_return_a_partially_valid_batch(change):
    data = json.loads(envelope())
    data["choices"][0]["message"].update(change)
    with (
        patch("triage.llm.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(data).encode())),
        pytest.raises(BudgetExceeded, match="^model_invalid_response$"),
    ):
        _client().chat([], Budget())


@pytest.mark.parametrize("raw", ['{"pod":"a","pod":"b"}', "[1]", '{"broken"', "null", '{"t":NaN}'])
def test_model_argument_string_remains_unparsed_instead_of_selecting_a_duplicate(raw):
    data = json.loads(envelope())
    data["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = raw
    with patch("triage.llm.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
        reply = _client().chat([], Budget())
    assert reply.tool_calls[0]["arguments"] == {"_unparsed": raw}
