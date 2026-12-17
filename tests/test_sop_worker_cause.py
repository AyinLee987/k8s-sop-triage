"""Separate worker delay observations from specific configuration attributions."""

import json
from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster
from sop_worker_cause_replay import CPU, DELAY, HELD, POD, SUPPORTED, build, run

from triage.agents import CodeSopAgent, RuleBaselineAgent, worker_timing
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.schema import Diagnosis
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("model", [True, False])
@pytest.mark.parametrize("mode", [*HELD, *SUPPORTED])
def test_attribution_requires_one_matching_setting(mode, model):
    decision, tools = run(mode, model)
    assert tools.budget.tool_calls == 6 and tools.budget.model_calls == int(model)
    if mode in HELD:
        assert decision.status == "undetermined" and decision.object is None
        assert decision.unknowns and POD in decision.evidence[0] and "7500" in decision.evidence[0]
    else:
        assert decision.status == "root_cause_found" and decision.cause_category == SUPPORTED[mode]
        assert decision.object == {"kind": "Deployment", "name": "worker", "namespace": NS}
        assert {"delay": "PROCESSING_DELAY_MS=7000", "cpu": "limits.cpu=30m", "fraction": "limits.cpu=0.05"}[
            mode
        ] in decision.evidence


@pytest.mark.parametrize(
    "change",
    [
        {"cause_category": CPU},
        {"cause_category": "config_drift"},
        {"object": {"kind": "Deployment", "name": "api"}},
        {"object": {"kind": "StatefulSet", "name": "worker"}},
        {"object": {"kind": "Deployment", "name": "worker", "namespace": "other"}},
        {"evidence": []},
        {"evidence": ["PROCESSING_DELAY_MS=70000"]},
        {"evidence": ["OTHER_PROCESSING_DELAY_MS=7000"]},
        {"status": "no_fault_found"},
    ],
)
def test_confident_model_must_identify_the_actual_setting_and_target(change):
    tools = build("delay")
    payload = {
        "status": "root_cause_found",
        "object": {"kind": "Deployment", "name": "worker"},
        "cause_category": DELAY,
        "evidence": ["PROCESSING_DELAY_MS=7000"],
        **change,
    }
    model = FakeLLM([ChatResult(json.dumps(payload))])
    decision = CodeSopAgent(model).diagnose("check", NS, tools).diagnosis
    assert decision.status == "undetermined" and POD in decision.evidence[0]
    assert tools.budget.model_calls == 1 and tools.budget.tool_calls == 6
    assert "PROCESSING_DELAY_MS=7000" in model.seen[0][-1]["content"]


@pytest.mark.parametrize("status", ["undetermined", "budget_exhausted"])
def test_no_autocompletion_of_an_abstention(status):
    supported, _ = run("delay")
    proposal = Diagnosis(status)
    assert worker_timing.checked(proposal, supported) is proposal


@pytest.mark.parametrize(
    "key, value",
    [
        ("kind", "StatefulSet"),
        ("name", "api"),
        ("namespace", None),
        ("containers", None),
        ("containers", [None]),
        ("containers", []),
        ("desired", True),
        ("ready", 0),
        ("updated", 1.0),
        ("available", 2),
        ("error", None),
    ],
)
def test_invalid_or_mismatched_deployments_are_not_settings(key, value):
    row = build("delay").get_workload("deployment", "worker")
    assert worker_timing._setting({**row, key: value}, NS, 7500) is None


@pytest.mark.parametrize(
    "field, value",
    [
        ("command", None),
        ("command", ["python", "-m", "app.api"]),
        ("env", None),
        ("env", [None]),
        ("resources", None),
        ("resources", {"limits": "50m"}),
        ("resources", {}),
    ],
)
def test_incomplete_spec_is_not_actionable(field, value):
    row = build("delay").get_workload("deployment", "worker")
    row["containers"][0][field] = value
    assert worker_timing._setting(row, NS, 7500) is None


@pytest.mark.parametrize("cpu", ["-50m", "0", "inf", "NaN", 50, True, "30 m", "51m", "0.0501", "1e-3"])
def test_only_supported_cpu_values_at_or_below_threshold(cpu):
    workload = build("cpu").get_workload("deployment", "worker")
    workload["containers"][0]["resources"]["limits"]["cpu"] = cpu
    assert worker_timing._setting(workload, NS, 7500) is None


@pytest.mark.parametrize("fast_first", [False, True])
def test_any_short_commit_is_inconsistent_even_outside_last_five(fast_first):
    cluster = FakeCluster("worker_slow")
    fast = '{"phase":"committed","elapsed_ms":9999.999}'
    rows = cluster.logs[POD] * 2
    cluster.logs[POD] = [fast, *rows] if fast_first else [*rows, fast]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    decision = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert decision.status == "undetermined" and decision.unknowns


def test_long_observation_preserves_the_fact_beyond_the_display_limit():
    cluster = FakeCluster("worker_slow")
    cluster.logs[POD] = [json.dumps({"padding": "unused" * 100, "phase": "committed", "elapsed_ms": 10005})]
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    decision = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert decision.cause_category == DELAY and POD in decision.evidence[0]
    assert "elapsed_ms" in decision.evidence[0] and "unused" not in decision.evidence[0]


def test_deployment_read_is_not_modified():
    row = build("delay").get_workload("deployment", "worker")
    saved = deepcopy(row)
    assert worker_timing._setting(row, NS, 7000).category == DELAY
    for value in (6999, None, True, 0):
        assert worker_timing._setting(row, NS, value) is None
    assert saved == row
