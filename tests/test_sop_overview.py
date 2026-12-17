"""A bounded response may omit display fields, never the last unhealthy Pod."""

import json
from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_overview_replay import STATES, decision, inventory, run

from triage.agents import CodeSopAgent, RuleBaselineAgent, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner, KubeResult
from triage.llm import FakeLLM
from triage.tools import ReadOnlyTools

_EXPECTED = {
    "healthy": ("no_fault_found", None, None),
    "client_only": ("undetermined", "Deployment", "api"),
    "redis_target_port": ("service_misconfigured", "Service", "redis"),
    "redis_down": ("dependency_down", "StatefulSet", "redis"),
    "image": ("image_unavailable", "Deployment", "api"),
    "oom": ("memory_limit_too_low", "Deployment", "worker"),
    "api_host_notready": ("dependency_unreachable", "Deployment", "api"),
    "redis_data_full": ("dependency_memory_full", "StatefulSet", "redis"),
}


def _tools(state, extra, limit):
    return ReadOnlyTools(FakeRunner(inventory(state, extra).handle), NS, Budget(), max_chars=limit)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("extra", [0, 16])
def test_default_limit_keeps_full_conclusion_and_query_budget(state, extra):
    reference, original = run(state, extra, 100000)
    result, tools = run(state, extra, 6000)
    kind, (owner, name, ns) = decision(result)
    assert (kind, owner, name) == _EXPECTED[state]
    assert ns == (NS if name else None)
    assert result == reference
    assert tools.budget.tool_calls == original.budget.tool_calls
    assert sorted(tools.runner.calls) == sorted(original.runner.calls)
    if state == "redis_target_port":
        assert "service/redis targetPort=6380" in result.evidence[0]


@pytest.mark.parametrize("state", STATES)
def test_only_node_and_container_start_can_be_omitted(state):
    original = _tools(state, 16, 100000).overview()
    saved = deepcopy(original)

    def size(v):
        return len(json.dumps(v, ensure_ascii=False))

    short = _tools(state, 16, 6000).overview()
    assert size(short) <= 6000 < size(original)
    assert _tools(state, 16, size(original)).overview() == original
    assert _tools(state, 16, size(original) - 1).overview() == short
    assert _tools(state, 16, size(short)).overview() == short
    assert _tools(state, 16, size(short) - 1).overview()["truncated"]
    assert [(a.name, a.branch, a.representative.get("name")) for a in sop_steps.find_abnormal(original)] == [
        (a.name, a.branch, a.representative.get("name")) for a in sop_steps.find_abnormal(short)
    ]
    for pod in saved["pods"]:
        del pod["node"]
        for container in pod["containers"]:
            container.pop("running_since", None)
    saved.update(omitted_fields=["pods[].node", "pods[].containers[].running_since"])
    assert saved == short


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("code", [True, False])
def test_overflow_cannot_select_the_all_healthy_branch(state, code):
    tools = _tools(state, 30, 6000)
    agent = CodeSopAgent(FakeLLM([])) if code else RuleBaselineAgent()
    result = agent.diagnose("check", NS, tools).diagnosis
    assert result.status == "undetermined" and "截断" in repr(result.unknowns)
    assert result.object is None and not result.evidence
    assert tools.budget.tool_calls == len(tools.runner.calls) == 1 and not tools.budget.model_calls


@pytest.mark.parametrize("damage", ["failed", "empty", "missing", "malformed", "foreign", "other", "nameless"])
@pytest.mark.parametrize("code", [True, False])
def test_incomplete_or_cross_namespace_inventory_is_not_a_clean_report(damage, code):
    cluster = inventory("healthy", 0)

    def handle(args):
        if damage == "failed":
            return KubeResult(False, "", "unavailable", 1)
        if damage == "empty":
            return cluster._json({"items": []})
        if damage == "missing":
            return cluster._json({})
        if damage == "malformed":
            return cluster._json({"items": {}})
        data = json.loads(cluster.handle(args).stdout)
        victim = data["items"][-1]
        if damage == "other":
            victim["kind"] = "Other"
        if damage == "foreign":
            victim["metadata"]["namespace"] = "unrelated"
        if damage == "nameless":
            del victim["metadata"]["name"]
        return cluster._json(data)

    tools = ReadOnlyTools(FakeRunner(handle), NS, Budget())
    agent = CodeSopAgent(FakeLLM([])) if code else RuleBaselineAgent()
    result = agent.diagnose("check", NS, tools).diagnosis
    assert result.status == "undetermined" and result.unknowns
    assert len(tools.runner.calls) == 1 and not tools.budget.model_calls
