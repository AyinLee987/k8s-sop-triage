"""Worker step 5 must use a top-level measurement from the actual worker."""

import json

import pytest
from fake_cluster import NS, FakeCluster
from sop_worker_time_replay import API, BROKEN, FAST, SCHEDULES, SLOW, WORKER, run

from triage.agents import CodeSopAgent, RuleBaselineAgent, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("model", [False, True])
@pytest.mark.parametrize("group,pod,lines", [(g, p, l) for g, samples in SCHEDULES.items() for p, l in samples])
def test_fixed_decisions_and_route(model, group, pod, lines):
    decision, tools = run(group, pod, lines, model=model)
    expected = "undetermined"
    if group == "other":
        expected = "no_fault_found"
    elif group == "supported" and not model:
        expected = "root_cause_found"
        assert decision.cause_category == "processing_too_slow"
        assert decision.object == {"name": "worker", "kind": "Deployment", "namespace": NS}
        assert WORKER in decision.evidence[0] and lines[-1] in decision.evidence[0]
    assert decision.status == expected
    reached = [e["workload"] for e in tools.trace.events if e["name"] == "slow_processing"]
    assert reached == (["Deployment/worker"] if model and group == "supported" else [])
    assert tools.budget.model_calls == int(model)
    if group == "invalid":
        assert WORKER in repr(decision.unknowns) and "耗时" in repr(decision.unknowns)
    assert tools.budget.duplicate_calls == 0


@pytest.mark.parametrize(
    "value",
    [
        "-1",
        "true",
        "false",
        "null",
        "[]",
        "{}",
        '"5000"',
        "NaN",
        "Infinity",
        "-Infinity",
        "1e400",
        "5e99999999999999999999",
        "5000.5.1",
        '8000, "elapsed_ms": 0',
        '8000, "context":{"x":1, "x":2}',
        "9" * 5000,
    ],
)
def test_invalid_time_cannot_abort_or_hide_the_next_row(value):
    row = '{"phase":"committed","elapsed_ms":' + value + "}"
    assert sop_steps._worker_event(row).timing_gap
    assert sop_steps.slow_lines([row, FAST, SLOW]) == [SLOW]


@pytest.mark.parametrize("field", ["event", "phase"])
@pytest.mark.parametrize(
    "value,slow",
    [
        ("5000", True),
        ("5000e-3", False),
        ("5e3", True),
        ("4999.9999999999999999999", False),
        ("5000.000000000000000001", True),
        ("0.5e+4", True),
        ("0", False),
    ],
)
def test_decimal_threshold_and_field_name(field, value, slow):
    row = '{"' + field + '":"committed","elapsed_ms":' + value + "}"
    result = sop_steps._worker_event(row)
    assert result.slow == slow and result.consuming and not result.timing_gap


@pytest.mark.parametrize("word", ["acked", "claimed", "committed"])
@pytest.mark.parametrize("actual", [True, False])
def test_only_a_real_activity_marker_can_exclude_wrong_command(word, actual):
    cluster = FakeCluster("healthy")
    container = cluster.deploys["worker"]["spec"]["template"]["spec"]["containers"][0]
    container["command"] = ["uvicorn", "application"]
    row = {"phase": word} if actual else {"phase": "started", "description": word}
    cluster.logs[WORKER] = [json.dumps({**row, "elapsed_ms": 45})]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    result = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert (result.cause_category == "wrong_command") == (not actual)


def test_activity_and_time_belong_to_their_own_workload():
    cluster = FakeCluster("healthy")
    cluster.logs[WORKER] = ['{"phase":"started"}', BROKEN, BROKEN]
    cluster.logs[API] = [SLOW]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    app = sop_steps.collect_app_logs(tools, tools.overview())
    assert not app["worker_consuming"] and not app["slow_lines"]
    assert len(app["log_gaps"]) == 1 and WORKER in app["log_gaps"][0]


def test_supported_slow_diagnosis_with_matching_configuration_is_kept():
    cluster = FakeCluster("worker_slow")
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    data = {
        "status": "root_cause_found",
        "object": {"kind": "Deployment", "name": "worker", "namespace": NS},
        "cause_category": "processing_too_slow",
        "evidence": ["PROCESSING_DELAY_MS=10000"],
    }
    model = FakeLLM([ChatResult(json.dumps(data))])
    decision = CodeSopAgent(model).diagnose("check", NS, tools).diagnosis
    assert decision.status == "root_cause_found" and decision.cause_category == "processing_too_slow"
    assert "PROCESSING_DELAY_MS=10000" in model.seen[0][-1]["content"]
