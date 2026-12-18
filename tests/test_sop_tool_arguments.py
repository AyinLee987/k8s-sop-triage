"""Mistyped model arguments must never turn into different reads or hide reset failures."""

import json

import pytest
from sop_tool_arguments_replay import CONTROLS, INVALID, NS, POD, prepare, repair, trial

from triage.agents import TextSopAgent
from triage.budget import Budget
from triage.lifecycle import EnvironmentError_
from triage.runner import run_matrix
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("arm", ["text", "code"])
@pytest.mark.parametrize("case", list(INVALID))
def test_feedback_without_dispatch_or_crash(arm, case):
    result = trial(arm, case)
    assert result == {
        "result": "bad_arguments",
        "recorded": True,
        "reads": 13 if arm == "code" else 0,
        "requests": 3 if arm == "code" else 2,
        "previous": False,
    }


@pytest.mark.parametrize("arm", ["text", "code"])
@pytest.mark.parametrize("case", list(CONTROLS))
def test_regular_tools_remain_available(arm, case):
    data = trial(arm, case)
    assert data["recorded"] and data["result"] == "returned" and not data["previous"]


@pytest.mark.parametrize("arm", ["text", "code"])
def test_typed_feedback_allows_a_current_log_retry_with_original_read_budget(arm):
    assert repair(arm) == {
        "old": 0,
        "corrected": 1,
        "steps": 1,
        "reads": 14 if arm == "code" else 1,
        "requests": 4 if arm == "code" else 3,
    }


@pytest.mark.parametrize(
    "name,args",
    [
        ("get_pod", {"name": None}),
        ("get_pod", {"name": "synthetic-private-field\nmarker"}),
        ("get_pod", {"name": "synthetic-private-field value"}),
        ("get_logs", {"pod": POD, "synthetic-private-field": True}),
        ("get_logs", {"pod": POD, "previous": 1}),
        ("get_events", {"object_name": None}),
        ("overview", None),
        ("overview", []),
        ("overview", {"namespace": False}),
        ("get_workload", {"kind": "synthetic-private-field", "name": "api"}),
        ("get_logs", {"pod": "a", "tail": float("inf")}),
    ],
)
def test_rejection_is_sanitized_and_does_not_claim_a_tool_read(name, args):
    _, runner = prepare("text", "regular")
    tools = ReadOnlyTools(runner, NS, Budget())
    for _ in range(2):
        response = tools.dispatch(name, args)
        assert response["error"] == "bad_arguments"
        assert "synthetic-private-field" not in repr((response, tools.trace.events))
    assert (
        tools.budget.tool_calls == tools.budget.duplicate_calls == 0 and not runner.calls and not tools._cache
    )
    assert [r["type"] for r in tools.trace.events] == ["tool_rejected"] * 2


def test_bad_arguments_cannot_bypass_the_model_budget():
    model, runner = prepare("text", "bad_tail")
    tools = ReadOnlyTools(runner, NS, Budget(max_model_calls=1))
    result = TextSopAgent(model).diagnose("check", NS, tools)
    assert result.diagnosis.status == "budget_exhausted" and tools.budget.model_calls == 1 and not runner.calls


@pytest.mark.parametrize("arm", ["text", "code"])
def test_invalid_tool_and_reset_failure_are_recorded_together(arm, tmp_path):
    class Lifecycle:
        def verify_healthy(self, log):
            pass

        def precheck(self, sc, log):
            pass

        def inject(self, sc, log):
            return None

        def confirm(self, sc, log):
            pass

        def reset(self, sc, log):
            raise EnvironmentError_("simulated reset failure")

    sc = {
        "id": "synthetic",
        "split": "dev",
        "symptom": "check",
        "answer": {"status": "no_fault_found", "cause_category": "no_fault"},
    }
    model, runner = prepare(arm, "bad_tail")
    path = tmp_path / "rows.jsonl"
    code = run_matrix(Lifecycle(), [sc], [arm], 2, model, runner, NS, path, budget_factory=Budget)
    assert code == 2
    record = json.loads(path.read_bytes())
    assert record["reset_failure"] == "simulated reset failure" and record["stop_reason"] == "submitted"
    [event] = [e for e in record["trace"] if e["type"] == "tool_rejected"]
    assert event["name"] == "get_logs" and event["field"] == "tail"
    assert record["usage"]["prompt_tokens"] == 1000 * record["budget"]["model_calls"]
