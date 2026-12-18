"""Recover only explicit false clears with direct, current evidence in the API route."""

import json

import pytest
from sop_api_selector_replay import (
    CLEAR,
    CONTROLS,
    DECISION,
    GENUINE,
    NS,
    handle_for,
    paired,
    run,
)

from triage.agents import CodeSopAgent
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools

ROUTE = "Requests through Service/api fail"


@pytest.mark.parametrize("mode", GENUINE)
@pytest.mark.parametrize("reply", [CLEAR, DECISION])
def test_restore_object_and_concrete_selector_without_extra_reads(mode, reply):
    result, tools, model = run(mode, reply, True, symptom=ROUTE)
    d = result.diagnosis
    observed = "api-canary" if mode == "alternate" else "api-v2"
    assert result.notes == ["recover_api_selector"]
    assert d.object == {"kind": "Service", "name": "api", "namespace": NS}
    assert d.status == "root_cause_found" and d.cause_category == "service_misconfigured"
    assert "app=" + observed in d.cause and "app=api" in d.cause
    assert all(e in model.seen[0][-1]["content"] for e in d.evidence[:2])
    assert "selector=" in d.evidence[0] and observed in d.evidence[0] and "ready_endpoints=[]" in d.evidence[1]
    assert "app=api" in d.evidence[2] and "endpoints=[]" in d.evidence[3]
    assert "api-6c9f-a" in d.evidence[2] and d.unknowns
    assert sum(e.get("name") == "recover_api_selector" for e in tools.trace.events) == 1
    assert tools._route_review is None
    assert "svc-a" not in repr((d, model.seen, tools.trace.events))
    assert "slice-a" not in repr((d, model.seen, tools.trace.events))
    assert tools.budget.tool_calls == (12 if mode == "three" else 11) and tools.budget.model_calls == 1
    control, previous, old = run(mode, reply, False, symptom=ROUTE)
    assert control.diagnosis.status == "no_fault_found" and not control.notes
    assert old.seen == model.seen and sorted(previous.runner.calls) == sorted(tools.runner.calls)


@pytest.mark.parametrize("mode", CONTROLS)
@pytest.mark.parametrize("reply", [CLEAR, DECISION])
def test_keep_existing_result_for_inconclusive_and_competing_evidence(mode, reply):
    assert not paired(mode, reply, symptom=ROUTE)["changed"]


@pytest.mark.parametrize(
    "reply",
    [
        {"decision": "no_fault", "reason": "pending"},
        {**CLEAR, "cause": "specific claim"},
        {**CLEAR, "object": {"kind": "Service", "name": "redis"}},
        {**CLEAR, "unknowns": ["review required"]},
        {**CLEAR, "evidence": ["additional history"]},
        {**CLEAR, "cause_category": "other"},
        {**CLEAR, "extra": None},
        '{"decision":"investigate","decision":"no_fault"}',
        '{"decision":"no_fault","value":NaN}',
        'comment {"decision":"no_fault"}',
        '{"decision":"no_fault"}' + " " * 3001,
        {
            "status": "root_cause_found",
            "cause_category": "service_misconfigured",
            "object": {"kind": "Service", "name": "redis"},
        },
        {
            "status": "root_cause_found",
            "cause_category": "service_misconfigured",
            "object": {"kind": "Service", "name": "api"},
        },
    ],
)
def test_do_not_rewrite_qualified_ambiguous_or_alternative_diagnoses(reply):
    assert not paired("original", reply, symptom=ROUTE)["changed"]


def test_reused_tool_cannot_donate_a_previous_inventory():
    agent = CodeSopAgent(FakeLLM([ChatResult(json.dumps(DECISION))]), recover_api_service=True)
    tools = ReadOnlyTools(FakeRunner(handle_for("original")), NS, Budget())
    tools.overview()
    result = agent.diagnose(ROUTE, NS, tools)
    assert result.diagnosis.status == "no_fault_found" and tools._route_review is None


def test_model_budget_stop_releases_the_observer():
    tools = ReadOnlyTools(FakeRunner(handle_for("original")), NS, Budget(max_model_calls=0))
    result = CodeSopAgent(FakeLLM([]), recover_api_service=True).diagnose(ROUTE, NS, tools)
    assert result.diagnosis.status == "budget_exhausted" and tools._route_review is None


def test_opt_in_is_explicit():
    assert "recover_api_service" not in CodeSopAgent().describe()
    assert CodeSopAgent(recover_api_service=True).describe()["recover_api_service"] is True
    with pytest.raises(TypeError):
        CodeSopAgent(recover_api_service=1)
