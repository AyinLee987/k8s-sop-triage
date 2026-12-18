"""Only a clean, first submission can use an earlier API selector proof."""

import json
from copy import deepcopy

import pytest
from sop_api_selector_replay import CONTROLS, GENUINE, NS, handle_for, run
from sop_api_submit_replay import FORM, GUARDS, INVESTIGATE, compare, packet

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import LLMClient
from triage.tools import ReadOnlyTools

ROUTE = "Requests through Service/api fail"


@pytest.mark.parametrize("mode", GENUINE)
@pytest.mark.parametrize("variant", ["direct", "short", "form", "raw"])
def test_recover_strict_submission_without_extra_queries(mode, variant):
    output = compare(mode, variant, symptom=ROUTE)
    assert output["changed"] and output["located"]
    assert output["reads"] == (14 if mode == "three" else 13)
    assert output["calls"] == output["reads"] - 2
    assert output["model"] == (1 if variant == "direct" else 2)
    result, tools, _ = run(mode, None, True, script=packet(variant), symptom=ROUTE)
    assert ("free_investigation" in result.notes) == (variant != "direct")
    assert result.notes[-1] == "recover_api_selector"
    assert result.stop_reason == "submitted"
    assert tools.trace.events[-1]["reason"] == (
        "false_clear" if variant == "direct" else "immediate_submission"
    )
    assert tools._route_review is None


@pytest.mark.parametrize("mode", CONTROLS)
def test_original_gaps_remain_gaps(mode):
    assert not compare(mode, "form", symptom=ROUTE)["changed"]


@pytest.mark.parametrize("variant", GUARDS)
def test_mixed_outputs_later_evidence_and_competing_leads_do_not_change(variant):
    assert not compare("original", variant, symptom=ROUTE)["changed"]


@pytest.mark.parametrize("variant", ["raw", "form", "direct"])
@pytest.mark.parametrize("reason", ["length", "content_filter", "unexpected", False])
def test_truncated_reply_with_a_parseable_inner_verdict_is_not_enough(variant, reason):
    script = packet(variant)
    script[-1].finish_reason = reason
    result, _, _ = run("original", None, True, script=script, symptom=ROUTE)
    assert "recover_api_selector" not in result.notes


@pytest.mark.parametrize(
    "field,value",
    [
        ("object", []),
        ("object", {"name": ""}),
        ("cause", "timeout"),
        ("unknowns", None),
        ("evidence", [False]),
        ("extra", False),
        ("status", "undetermined"),
        ("cause_category", "other"),
    ],
)
def test_empty_object_is_not_a_wildcard(field, value):
    script = packet("form")
    script[-1].tool_calls[0]["arguments"] = dict(FORM, **{field: value})
    result, _, _ = run("original", None, True, script=script, symptom=ROUTE)
    assert "recover_api_selector" not in result.notes


@pytest.mark.parametrize("change", ["consistent", "partial", "duplicate", "refusal", "wrong_id"])
def test_client_receipt_and_full_tool_submission_are_checked_together(change):
    client = LLMClient(base_url="https://example.invalid", api_key="unused", model="script")
    last = deepcopy(packet("raw")[-1].raw_message)
    if change == "duplicate":
        fn = last["tool_calls"][0]["function"]
        fn["arguments"] = '{"status":"root_cause_found",' + fn["arguments"][1:]
    if change == "refusal":
        last["refusal"] = "declined"
    if change == "wrong_id":
        last["tool_calls"][0]["id"] = ""
    script = iter(
        [
            {"message": {"role": "assistant", "content": json.dumps(INVESTIGATE)}, "finish_reason": "stop"},
            {"message": last, "finish_reason": "length" if change == "partial" else "tool_calls"},
        ]
    )
    client._post = lambda *args: {
        "usage": {"prompt_tokens": 75, "completion_tokens": 5},
        "choices": [next(script)],
    }
    tools = ReadOnlyTools(FakeRunner(handle_for("original")), NS, Budget())
    result = CodeSopAgent(client, recover_api_service=True).diagnose(ROUTE, NS, tools)
    assert ("recover_api_selector" in result.notes) == (change == "consistent")
    assert (
        result.diagnosis.status
        == {
            "consistent": "root_cause_found",
            "wrong_id": "budget_exhausted",
            "partial": "budget_exhausted",
            "refusal": "budget_exhausted",
            "duplicate": "undetermined",
        }[change]
    )
    if change in {"wrong_id", "partial", "refusal"}:
        assert result.stop_reason == "model_invalid_response"
    assert client.usage.prompt_tokens == 150 and client.complete_receipts == 2
    assert tools.budget.model_calls == 2 and tools.budget.tool_calls == 11
    assert tools._route_review is None
