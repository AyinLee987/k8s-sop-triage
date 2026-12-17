"""An app-config difference is insufficient on its own to assert a stream mismatch."""

import json
from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster
from sop_drift_replay import APP, HELD, SUPPORTED, T0, T1, T2, VALUE, build, run

from triage.agents import CodeSopAgent, RuleBaselineAgent, config_drift, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools, summarize_container_spec


@pytest.mark.parametrize("mode", [*SUPPORTED, *HELD, "unchanged"])
@pytest.mark.parametrize("model", [True, False])
def test_replicas_and_reference_must_agree_before_attribution(mode, model):
    result, tools = run(mode, model=model)
    if mode in SUPPORTED:
        assert result.status == "root_cause_found" and result.cause_category == "config_drift"
        assert result.object == {"name": APP, "namespace": NS, "kind": "ConfigMap"}
        assert result.evidence[0] == f"KEY_PREFIX: tiktok-lab -> {VALUE}"
        assert T0 in result.evidence[1] and T2 in result.evidence[3]
        assert (T1 if mode != "offset" else "18:02:00+08:00") in result.evidence[2]
        assert "11:00:00Z" not in repr(result.evidence)
        assert "可能" in result.cause and "实际加载" in result.unknowns[0]
    elif mode == "unchanged" and not model:
        assert result.status == "no_fault_found"
    else:
        assert result.status == "undetermined" and result.unknowns and result.object is None
    extra = mode in (*SUPPORTED, "explicit_api", "wrong_source")
    reads = [cmd for cmd in tools.runner.calls if "deployment" in cmd and "api" in cmd]
    assert len(reads) == int(extra) and tools.budget.tool_calls == 11 + int(extra) - int(mode == "missing_api")
    assert tools.budget.model_calls == int(model) and not tools.budget.duplicate_calls


@pytest.mark.parametrize(
    "proposal",
    [
        {"status": "no_fault_found"},
        {"decision": "no_fault"},
        {
            "status": "root_cause_found",
            "cause_category": "config_drift",
            "object": {"kind": "ConfigMap", "name": APP},
            "evidence": [VALUE],
        },
        {
            "status": "root_cause_found",
            "cause_category": "config_drift",
            "object": {"kind": "ConfigMap", "name": "redis-config"},
            "evidence": [f"KEY_PREFIX: tiktok-lab -> {VALUE}"],
        },
        {
            "status": "root_cause_found",
            "cause_category": "config_drift",
            "object": {"kind": "ConfigMap", "name": APP, "namespace": "another"},
            "evidence": [f"KEY_PREFIX: tiktok-lab -> {VALUE}"],
        },
    ],
)
@pytest.mark.parametrize("mode", ["phase", "mixed_api", "other_key"])
def test_observed_deviation_is_neither_a_clean_bill_nor_a_license_to_invent_a_target(mode, proposal):
    model = FakeLLM([ChatResult(json.dumps(proposal))])
    result = CodeSopAgent(model).diagnose("check", NS, build(mode)).diagnosis
    assert result.status == "undetermined" and result.unknowns


@pytest.mark.parametrize(
    "sources",
    [
        [],
        [{"secretRef": {"name": APP}}],
        [{"prefix": "ALT_", "configMapRef": {"name": APP}}],
        [{"configMapRef": {"name": "different"}}],
        [{"configMapRef": {"name": APP, "optional": True}}],
        [{"configMapRef": {"name": APP}}, {"configMapRef": {"name": "extra"}}],
    ],
)
def test_a_name_in_the_display_list_is_not_a_verified_reference(sources):
    assert not summarize_container_spec({"envFrom": sources}).get("prefix_from_app_config")


@pytest.mark.parametrize(
    "entry", [{"value": "literal"}, {"valueFrom": {"configMapKeyRef": {"name": APP, "key": "other"}}}, {}]
)
def test_direct_override_or_unspecified_value_blocks_provenance(entry):
    result = summarize_container_spec(
        {"envFrom": [{"configMapRef": {"name": APP}}], "env": [{"name": "KEY_PREFIX", **entry}]}
    )
    assert not result.get("prefix_from_app_config")


@pytest.mark.parametrize(
    "damage", ["late", "missing", "shortened", "duplicate", "restart", "sidecar", "owner", "not_ready"]
)
def test_all_worker_replicas_and_container_clocks_are_required(damage):
    overview = build("phase").overview()
    worker = next(p for p in overview["pods"] if p["app"] == "worker")
    current = worker["containers"][0]
    if damage == "late":
        worker["created"] = "2026-11-20T10:05:00Z"
    elif damage == "missing":
        del current["running_since"]
    elif damage == "shortened":
        worker["containers"] = []
    elif damage == "duplicate":
        overview["pods"].append(deepcopy(worker))
    elif damage == "restart":
        current["restarts"] = True
    elif damage == "sidecar":
        current["name"] = "api"
    elif damage == "owner":
        worker["owner"] = "ReplicaSet/other-123"
    elif damage == "not_ready":
        current["ready"] = False
    assert config_drift._replicas(overview, "worker", sop_steps.owner_workload) is None


@pytest.mark.parametrize(
    "patch",
    [
        {"namespace": "elsewhere"},
        {"name": "another"},
        {"truncated": True},
        {"clipped_keys": ["KEY_PREFIX"]},
        {"data": {}},
        {"error": "bad_output"},
    ],
)
def test_incomplete_config_does_not_vindicate_a_healthy_cluster(patch):
    cluster = FakeCluster("healthy")
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    read = tools.get_configmap

    def damaged(name):
        result = read(name)
        return {**result, **patch} if name == APP else result

    tools.get_configmap = damaged
    result = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert result.status == "undetermined" and result.unknowns


def test_shortened_overview_cannot_prove_old_api_configuration():
    tools = build("phase")
    before = tools.overview()
    snapshot = deepcopy(before)
    for pod in snapshot["pods"]:
        for container in pod["containers"]:
            container.pop("running_since", None)
    tools.overview = lambda: snapshot
    answer = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert answer.status == "undetermined" and tools.budget.tool_calls == 11
